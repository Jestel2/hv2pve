"""Owned UI jobs that drive discovery, source capture and the maintained CLI.

The HTTP layer authenticates one operator before submission. Job inputs select
an action and owned migration; scripts, state paths and transfers are generated
server-side. Request IDs make uncertain submissions idempotent. A singleton
worker and per-migration leases reject overlapping work. Restarted jobs become
INTERRUPTED, never silently replayed. Lifecycle actions use scoped authorization
and durable checkpoints; recovery resumes the original captured job inputs.
"""
from concurrent.futures import ThreadPoolExecutor
import base64
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import urllib.request
from urllib.parse import urlparse
import uuid

from connections import Connections
from guests import PROFILES
from state import MigrationState, atomic_json, utc_now
from lifecycle import Lifecycle, ACTIONS as LIFECYCLE_ACTIONS, CONFIRMED, file_hash
from datetime import datetime, timezone
import guided_run
import capacity
from task_management import TaskManagement, Cancelled


class ConsoleJobs:
    actions={'discover','test-connections','prepare-source','preflight','baseline','seed','sync','test-start','test-stop','mark-tested','final-sync','inspect-recovery','resume-job','resolve-baseline-failure','select-guest-profile'} | LIFECYCLE_ACTIONS | guided_run.ACTIONS
    helper_release_api='https://api.github.com/repos/Jestel2/hv2pve/releases/latest'
    helper_asset_name='hv2pve-rct-win-x64.exe'

    def __init__(self, workspace):
        self.workspace=workspace
        self.connections=Connections(workspace.root, workspace.environment)
        self.directory=workspace.root/'jobs'
        self.directory.mkdir(mode=0o700,exist_ok=True)
        self.lease=os.open(self.directory/'.worker',os.O_CREAT|os.O_RDWR,0o600)
        try: fcntl.flock(self.lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except Exception:
            os.close(self.lease);raise
        self.mutex=threading.RLock()
        self.pool=ThreadPoolExecutor(max_workers=2)
        self.active=set()
        self.current=threading.local()
        self.management=TaskManagement(self)
        for path in self.directory.glob('*.json'):
            record=json.loads(path.read_text())
            if record['status'] in {'QUEUED','RUNNING'}:
                record.update(status='INTERRUPTED',recovery_required=True,error='Worker restarted; inspect source and destination before retrying',finished_at=utc_now())
                atomic_json(path,record)

    def close(self):
        self.pool.shutdown(wait=True);os.close(self.lease)

    def records(self):
        # Idempotency and conflict checks cover the complete journal, even when
        # the UI only displays the most recent records.
        return sorted([json.loads(p.read_text()) for p in self.directory.glob('*.json')],
                      key=lambda j:j['created_at'], reverse=True)

    @staticmethod
    def public_job(record):
        value={k:v for k,v in record.items() if k not in {'request','settings','environment','source_task','cli_steps'}}
        value['checkpoints']=[{'label':step['label'],'status':step['status']} for step in record.get('cli_steps',{}).values()]
        value['checkpoints'] += [{'label':name,'status':step['status']} for name,step in record.get('effects',{}).items()]
        value['resumable']=bool(record.get('request')) and record.get('recovery_required',False) and not record.get('source_terminal_failure')
        return value

    def list(self):
        values=[]
        for record in [r for r in self.records() if not r.get('guided_parent') and not r.get('archived_at')][:100]:
            value=self.public_job(record)
            value['cancel_requested']=self.management.requested(record)
            if record.get('recovery_required') and self.validation_rejection(record):
                # Legacy jobs remain blocked until live inspection, but a
                # completed rejected request must not advertise Resume.
                value['resumable']=False
            values.append(value)
        return values

    def submit(self,payload):
        allowed={'action','migration_id','request_id','consistency','checks','confirm','scope',
                 'driver_iso','catalog_sha256','recovery_job','guest_profile','cutover_policy','run_id','gate'}
        if not isinstance(payload,dict) or set(payload)-allowed:
            raise ValueError('Unknown job fields')
        action=payload.get('action')
        if action not in self.actions:raise ValueError('Unsupported console action')
        body={k:v for k,v in payload.items() if k!='request_id'}
        request_id=str(uuid.UUID(payload['request_id']))
        migration=body.get('migration_id')
        environment_action=action in {'discover','test-connections','prepare-source'}
        if environment_action and migration:raise ValueError('Environment job must not select a migration')
        state=None if environment_action else self.workspace.state(migration)
        if action in {'baseline','start-run'} and state and not body.get('consistency'):
            profile=PROFILES.get(state.source.get('guest_profile'))
            if profile:
                body['consistency']='CrashConsistent' if profile.family == 'linux' else 'ApplicationConsistent'
        if 'consistency' in body and action not in {'baseline','start-run'}:raise ValueError('Consistency is only used by baseline or run setup')
        if body.get('consistency','ApplicationConsistent') not in {'ApplicationConsistent','CrashConsistent'}:raise ValueError('Unknown consistency')
        profile=PROFILES.get(state.source.get('guest_profile')) if state else None
        if action in {'baseline','start-run'} and profile and profile.family == 'linux' and body.get('consistency') != 'CrashConsistent':
            raise ValueError('Linux profiles require crash-consistent capture with this Hyper-V provider')
        if not isinstance(body.get('checks',[]),list) or any(not isinstance(c,str) for c in body.get('checks',[])):raise ValueError('Invalid preparation checks')
        permitted={'confirm':CONFIRMED|{'final-sync','resume-job','resolve-baseline-failure'}|guided_run.ACTIONS,'scope':{'authorize-cutover','start-run'},
                   'driver_iso':{'prepare-windows-hardware'},'catalog_sha256':{'install-windows-driver'},
                   'recovery_job':{'inspect-recovery','resume-job','resolve-baseline-failure'},
                   'guest_profile':{'select-guest-profile'},
                   'checks':{'seed','mark-tested','authorize-cutover','record-cutover','begin-rollback','record-rollback'}|guided_run.ACTIONS,
                   'cutover_policy':{'start-run'},'run_id':{'continue-run'},'gate':{'continue-run'}}
        for field,actions in permitted.items():
            if field in body and action not in actions:raise ValueError(field+' is not used by this operation')
        if action in CONFIRMED|{'final-sync','resume-job','resolve-baseline-failure'}|guided_run.ACTIONS and body.get('confirm')!=state.source['vm_name']:
            raise ValueError('Type the exact source VM name to confirm this stage')
        digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
        with self.mutex:
            if migration and (self.management.archives/'migrations'/migration/'cleanup.json').exists():
                raise ValueError('This migration is being cleaned up or is archived')
            records=self.records()
            for old in records:
                requests=[{'request_id':old.get('request_id'),'digest':old.get('digest')},*old.get('recovery_requests',[])]
                for prior in requests:
                    if prior['request_id']==request_id:
                        if prior['digest']!=digest:raise ValueError('Request ID belongs to another operation')
                        return self.public_job(old)
            key=migration or 'environment'
            if key in self.active or (environment_action and self.active) or 'environment' in self.active:
                raise ValueError('A conflicting job is already running')
            settings=self.connections.settings();environment=self.workspace.environment()
            owner=next((r for r in records if r.get('guided') and r.get('migration_id')==migration and r['status'] not in {'SUCCEEDED','CANCELLED'} and not r.get('archived_at')),None)
            if owner and action not in {'continue-run','inspect-workflow','inspect-guest','inspect-recovery','resume-job'}:
                raise ValueError('This migration belongs to a guided run; continue or inspect that run')
            if owner and action in {'inspect-recovery','resume-job'} and body.get('recovery_job')!=owner['id']:
                raise ValueError('Inspect or resume the owning guided run')
            if action=='continue-run':
                if not owner or body.get('run_id')!=owner['id']:raise ValueError('Select the current guided run')
                guided_run.continue_run(owner,body,settings,environment,state)
                owner.setdefault('recovery_requests',[]).append({'request_id':request_id,'digest':digest})
                self.stage(owner,'Continuing verified checkpoint')
                submitted=self.public_job(owner);self.active.add(key)
                self.pool.submit(self.run,owner,owner['request'],settings,environment,key)
                return submitted
            if action=='resume-job':
                original=next((r for r in records if r['id']==body.get('recovery_job') and r['migration_id']==migration),None)
                if not original or original.get('archived_at') or original['status'] not in {'FAILED','INTERRUPTED'} or not original.get('request'):
                    raise ValueError('Select a retained recoverable job for this migration')
                if original.get('source_terminal_failure') or original.get('recovery_resolved') or self.validation_rejection(original):
                    raise ValueError('This operation has finished unsuccessfully and cannot be resumed')
                inspected=original.get('recovery_inspected_at')
                if not inspected or (datetime.now(timezone.utc)-datetime.fromisoformat(inspected)).total_seconds()>300:
                    raise ValueError('Inspect this interrupted job before resuming it')
                if original['settings']!=settings or original['environment']!=environment:
                    raise ValueError('Restore this job’s original connection and environment settings before recovery')
                (self.management.controls/(original['id']+'.json')).unlink(missing_ok=True)
                original.setdefault('attempts',[]).append({k:original.get(k) for k in ('status','error','finished_at')})
                original.setdefault('recovery_requests',[]).append({'request_id':request_id,'digest':digest})
                original.update(status='QUEUED',stage='Resuming inspected checkpoints',error=None)
                atomic_json(self.directory/(original['id']+'.json'),original)
                submitted=self.public_job(original);self.active.add(key)
                self.pool.submit(self.run,original,original['request'],settings,environment,key)
                return submitted
            if migration and action not in {'preflight','inspect-workflow','inspect-guest','inspect-recovery','resolve-baseline-failure'}:
                if any(r.get('migration_id')==migration and r.get('recovery_required') and r['status'] in {'FAILED','INTERRUPTED'} for r in records):
                    raise ValueError('Inspect and resume the retained interrupted job before another mutation')
            record={'id':str(uuid.uuid4()),'request_id':request_id,'digest':digest,'migration_id':migration,
                    'action':action,'status':'QUEUED','stage':'Queued','created_at':utc_now(),'error':None,
                    'request':body,'settings':settings,'environment':environment}
            if action=='start-run':record['guided']=guided_run.make_plan(state,body)
            needs_space=action in {'baseline','sync','final-sync','start-run'}
            if needs_space:
                reserved=sum(r.get('storage_reservation',0) for r in records if r['status'] in {'QUEUED','RUNNING'} and not r.get('guided_parent'))
                budget='sync' if action=='start-run' and state.phase!='DISCOVERED' else action
                record['storage_reservation']=capacity.require(self.workspace.root,state,budget,reserved)
            atomic_json(self.directory/(record['id']+'.json'),record)
            submitted=self.public_job(record);self.active.add(key)
            self.pool.submit(self.run,record,body,settings,environment,key)
            return submitted

    def reserved_by_others(self,record):
        return sum(r.get('storage_reservation',0) for r in self.records()
                   if r['status'] in {'QUEUED','RUNNING'} and r.get('migration_id')!=record.get('migration_id'))

    def stage(self,record,text):
        record.update(stage=text);atomic_json(self.directory/(record['id']+'.json'),record)
        parent=getattr(self.current,'parent',None)
        if parent and record.get('guided_parent')==parent['id']:
            parent['guided']['steps'][parent['guided']['cursor']]['status']=record['status']
            parent['stage']=record['action'].replace('-',' ')+' · '+text
            atomic_json(self.directory/(parent['id']+'.json'),parent)

    def cli(self,*args):
        """Own one CLI invocation and consume its durable exit receipt on resume.

        Missing or failed receipts never authorize rerunning disk imports or
        writes. A surviving helper can finish after the HTTP worker exits.
        """
        argv=['python3',str(Path(__file__).with_name('hv2pve.py')),*map(str,args)]
        record=getattr(getattr(self,'current',None),'record',None)
        if record is None:
            result=subprocess.run(argv,capture_output=True,text=True,timeout=86400)
            if result.returncode:raise RuntimeError(result.stderr[-3000:] or result.stdout[-3000:])
            return result.stdout[-16384:]
        identity=hashlib.sha256(json.dumps(argv).encode()).hexdigest()[:24]
        directory=self.directory/record['id'];directory.mkdir(mode=0o700,exist_ok=True)
        request=directory/(identity+'.request.json');receipt=directory/(identity+'.result.json')
        steps=record.setdefault('cli_steps',{})
        process=None
        if identity not in steps:
            atomic_json(request,{'argv':argv})
            steps[identity]={'label':str(args[0]).replace('-',' '),'status':'STARTED'}
            self.stage(record,steps[identity]['label'])
            process=subprocess.Popen(['python3',str(Path(__file__).with_name('durable_cli.py')),str(request),str(receipt)],
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
            steps[identity]['pid']=process.pid
            # Linux process start ticks distinguish PID reuse after a restart.
            stat=Path('/proc/'+str(process.pid)+'/stat')
            steps[identity]['start_ticks']=stat.read_text().split()[21] if stat.exists() else None
            self.stage(record,steps[identity]['label'])
        deadline=time.monotonic()+86400
        while not receipt.exists():
            step=steps[identity];pid=step.get('pid');stat=Path('/proc/'+str(pid)+'/stat')
            if not pid or not stat.exists() or stat.read_text().split()[21]!=step.get('start_ticks'):
                raise RuntimeError('CLI completion is uncertain: '+str(args[0])+'. Inspect retained state; the command will not be replayed.')
            if time.monotonic()>deadline:raise TimeoutError('CLI still running; resume inspection later')
            time.sleep(.25)
        result=json.loads(receipt.read_text())
        if process is not None:process.wait(timeout=5)
        if result.get('returncode')!=0:
            steps[identity]['status']='BLOCKED';self.stage(record,'CLI needs inspection')
            raise RuntimeError('Retained CLI failed; it will not be replayed: '+result.get('stderr','')[-3000:])
        steps[identity]['status']='SUCCEEDED';self.stage(record,steps[identity]['label'])
        return result.get('stdout','')

    def remote_flags(self,connection):
        host,user,port=connection.endpoint('proxmox')
        connection.ssh_base('proxmox')
        return ['--pve-host',host,'--pve-user',user,'--identity-file',str(connection.identity),
                '--known-hosts-file',str(connection.known_hosts),'--ssh-port',str(port)]

    def read_source(self,connection,path):
        text=connection.powershell('if(Test-Path -LiteralPath '+connection.literal(path)+'){[Console]::Write([IO.File]::ReadAllText('+connection.literal(path)+'))}')
        value=json.loads(text) if text.strip() else None
        if value is not None and not isinstance(value,dict):raise ValueError('Source receipt must be a JSON object')
        return value

    def source_task(self,connection,record,script,root):
        q=connection.literal
        task='HV2PVE-Console-'+record['id'];file=root+'\\job-'+record['id']+'.ps1';status=file+'.json'
        nonce=record['id']
        wrapper="$ErrorActionPreference='Stop';try{"+script+";@{nonce='"+nonce+"';status='SUCCEEDED'}|ConvertTo-Json|Set-Content -LiteralPath "+q(status)+" -Encoding utf8}catch{@{nonce='"+nonce+"';status='FAILED';error=$_.Exception.Message}|ConvertTo-Json|Set-Content -LiteralPath "+q(status)+" -Encoding utf8;throw}"
        digest=hashlib.sha256(wrapper.encode()).hexdigest()
        old=record.get('source_task')
        if old and old['sha256']!=digest:raise ValueError('Recovery source command differs from the retained task')
        if not old:
            record['source_task']={'task':task,'file':file,'receipt':status,'sha256':digest,'nonce':nonce}
            self.stage(record,'Submitting retained source task')
            encoded=base64.b64encode(wrapper.encode()).decode()
            connection.powershell('if((Test-Path -LiteralPath '+q(file)+') -or (Get-ScheduledTask -TaskName '+q(task)+' -ErrorAction SilentlyContinue)){throw "Task already exists; inspect it"};New-Item -ItemType Directory -Path '+q(root)+' -Force|Out-Null;[IO.File]::WriteAllBytes('+q(file)+',[Convert]::FromBase64String('+q(encoded)+'));$a=New-ScheduledTaskAction -Execute powershell.exe -Argument '+q('-NoProfile -ExecutionPolicy Bypass -File "'+file+'"')+';$p=New-ScheduledTaskPrincipal -UserId SYSTEM -LogonType ServiceAccount -RunLevel Highest;Register-ScheduledTask -TaskName '+q(task)+' -Action $a -Principal $p|Out-Null;Start-ScheduledTask -TaskName '+q(task))
        deadline=time.monotonic()+86400
        while time.monotonic()<deadline:
            outcome=self.read_source(connection,status)
            if outcome:
                if outcome.get('nonce')!=nonce:raise ValueError('Source receipt belongs to another submission')
                if outcome.get('status')!='SUCCEEDED':
                    record['source_terminal_failure']=outcome.get('status')=='FAILED'
                    self.stage(record,'Source capture failed')
                    raise RuntimeError(outcome.get('error','Source operation failed'))
                # Keep the task and frozen receipt. They prevent a later retry
                # from creating a second capture after a transport interruption.
                return outcome
            if old:
                observation=json.loads(connection.powershell('$t=Get-ScheduledTask -TaskName '+q(task)+' -ErrorAction SilentlyContinue;@{exists=($null -ne $t);state=if($t){$t.State.ToString()}else{"Missing"}}|ConvertTo-Json -Compress'))
                if not observation['exists'] or observation['state']!='Running':
                    raise RuntimeError('Source receipt missing and task not running; submission is uncertain and will not be repeated')
            time.sleep(5)
        raise TimeoutError('Source task still pending; inspect retained task '+task)

    def install_source(self,connection,record):
        # Resolve all local helper requirements before the first remote write.
        # Appliance builds carry their own commit-matched helper; a damaged
        # bundle must never silently select a different GitHub release.
        bundled=self.bundled_native_helper()
        if bundled:
            if connection.settings()['source_mode']!='ssh':
                raise ValueError('Bundled source tools require direct Windows OpenSSH; select SSH source mode')
            helper,helper_hash,helper_size=bundled
            helper_url=None
        else:
            helper_url,helper_hash,helper_size=self.native_helper_release()
            helper=None
        root=connection.settings()['source_tools']
        repo=Path(__file__).resolve().parents[1]
        files=[repo/'hyperv/HyperV2PVE.psm1',*[repo/'hyperv/scripts'/name for name in
                ('rct-baseline.ps1','native-sync.ps1','native-delta.ps1','console-baseline.ps1')]]
        self.stage(record,'Copying and hashing Hyper-V source scripts')
        for file in files:
            remote=root+'\\'+str(file.relative_to(repo)).replace('/','\\')
            q=connection.literal
            connection.powershell('New-Item -ItemType Directory -Path (Split-Path '+q(remote)+') -Force|Out-Null;[IO.File]::WriteAllBytes('+q(remote)+',[byte[]]@())')
            data=file.read_bytes()
            for start in range(0,len(data),1200):
                encoded=base64.b64encode(data[start:start+1200]).decode()
                connection.powershell('$f=[IO.File]::Open('+q(remote)+',[IO.FileMode]::Append);try{$b=[Convert]::FromBase64String('+q(encoded)+');$f.Write($b,0,$b.Length)}finally{$f.Dispose()}')
            actual=connection.powershell('[Console]::Write((Get-FileHash -LiteralPath '+q(remote)+' -Algorithm SHA256).Hash.ToLowerInvariant())').strip()
            if actual!=hashlib.sha256(data).hexdigest():raise ValueError('Source tool transfer hash differs')
        helper_path=connection.settings()['native_helper']
        remote_temp=helper_path+'.'+record['id']+'.tmp'
        q=connection.literal
        connection.powershell("if([Environment]::Is64BitOperatingSystem -ne $true){throw 'The native RCT helper requires 64-bit Windows'};New-Item -ItemType Directory -Path (Split-Path "+q(helper_path)+") -Force|Out-Null")
        existing=connection.powershell("if(Test-Path -LiteralPath "+q(helper_path)+"){[Console]::Write((Get-FileHash -LiteralPath "+q(helper_path)+" -Algorithm SHA256).Hash.ToLowerInvariant())}").strip()
        if existing!=helper_hash:
            if connection.settings()['source_mode']=='ssh':
                if helper is None:
                    self.stage(record,'Downloading and hashing self-contained helper on appliance')
                    helper=self.download_native_helper(helper_url,helper_hash,helper_size)
            else:
                self.stage(record,'Downloading and verifying native helper from Hyper-V guest')
            if helper is not None:
                self.stage(record,'Transferring and validating native helper on Hyper-V')
                host,user,port=connection.endpoint('hyperv');connection.ssh_base('hyperv')
                Connections.checked(['scp','-P',str(port),'-i',str(connection.identity),'-o','IdentitiesOnly=yes',
                                     '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                                     '-o','UserKnownHostsFile='+str(connection.known_hosts),str(helper),
                                     f'{user}@{host}:'+remote_temp.replace('\\','/')],600)
            else:
                # Guest-agent transport has no Windows SSH/SCP path. Let the
                # explicitly selected source VM fetch the same pinned release
                # asset over HTTPS, then verify it before publication.
                connection.powershell("$ErrorActionPreference='Stop';[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;try{Invoke-WebRequest -Uri "+q(helper_url)+' -OutFile '+q(remote_temp)+' -UseBasicParsing|Out-Null;$item=Get-Item -LiteralPath '+q(remote_temp)+';if($item.Length -ne '+str(helper_size)+"){throw 'Native helper length differs from release metadata'};$actual=(Get-FileHash -LiteralPath "+q(remote_temp)+" -Algorithm SHA256).Hash.ToLowerInvariant();if($actual -ne "+q(helper_hash)+"){throw 'Native helper SHA256 differs from release metadata'};$f=[IO.File]::OpenRead("+q(remote_temp)+');try{$a=$f.ReadByte();$b=$f.ReadByte()}finally{$f.Dispose()};if($a -ne 0x4d -or $b -ne 0x5a){throw \'Downloaded native helper is not a Windows executable\'};Move-Item -LiteralPath '+q(remote_temp)+' -Destination '+q(helper_path)+' -Force}finally{Remove-Item -LiteralPath '+q(remote_temp)+' -Force -ErrorAction SilentlyContinue}')
                return {'installed':len(files),'native_helper':helper_path,'native_helper_sha256':helper_hash,
                        'native_helper_changed':True,'helper_transport':'verified HTTPS download from Hyper-V guest'}
            expected=connection.powershell('[Console]::Write((Get-FileHash -LiteralPath '+q(remote_temp)+' -Algorithm SHA256).Hash.ToLowerInvariant())').strip()
            if expected!=helper_hash:raise ValueError('Native helper transfer hash differs; temporary file retained for inspection')
            connection.powershell('Move-Item -LiteralPath '+q(remote_temp)+' -Destination '+q(helper_path)+' -Force')
        return {'installed':len(files),'native_helper':helper_path,'native_helper_sha256':helper_hash,
                'native_helper_changed':existing!=helper_hash,'helper_transport':'verified appliance SCP' if existing!=helper_hash else 'already current'}

    def bundled_native_helper(self):
        """Verify the immutable release bundle, or retain legacy release lookup.

        Only absence of the entire bundle permits legacy behavior. Manifest
        names never control paths. Incomplete, linked or modified artifacts
        fail before any source-host changes. The installer owns this directory.
        """
        directory=Path(__file__).resolve().parent/'native-helper'
        if not directory.exists() and not directory.is_symlink():return None
        executable=directory/self.helper_asset_name
        manifest=directory/'manifest.json'
        if directory.is_symlink() or executable.is_symlink() or manifest.is_symlink():
            raise ValueError('Native helper bundle must not contain symlinks')
        try:
            metadata=json.loads(manifest.read_text())
            digest=metadata['sha256'];size=metadata['size'];commit=metadata['source_commit']
            if (not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest)
                    or type(size) is not int or not 2<=size<=128*1024*1024
                    or not isinstance(commit,str) or len(commit)!=40 or any(c not in '0123456789abcdef' for c in commit)):
                raise ValueError('Invalid native helper manifest')
            if executable.stat().st_size!=size:raise ValueError('Native helper bundle size mismatch')
            with executable.open('rb') as stream:
                if stream.read(2)!=b'MZ':raise ValueError('Native helper bundle is not a Windows executable')
                stream.seek(0)
                if hashlib.file_digest(stream,'sha256').hexdigest()!=digest:
                    raise ValueError('Native helper bundle SHA256 mismatch')
        except (OSError,KeyError,TypeError,json.JSONDecodeError) as error:
            raise ValueError('Incomplete or invalid native helper bundle') from error
        return executable,digest,size

    def native_helper_release(self):
        """Resolve the x64 helper and its digest from the canonical latest release.

        The source host receives only a release URL and expected SHA256; the
        appliance verifies any locally transferred copy before sending it.
        """
        headers={'Accept':'application/vnd.github+json','User-Agent':'HV2PVE-console',
                 'X-GitHub-Api-Version':'2022-11-28'}
        try:
            request=urllib.request.Request(self.helper_release_api,headers=headers)
            with urllib.request.urlopen(request,timeout=30) as response:
                release=json.load(response)
        except Exception as error:
            raise RuntimeError('Could not read the latest HV2PVE release from GitHub: '+str(error)) from error
        assets=release.get('assets',[]) if isinstance(release,dict) else []
        matches=[asset for asset in assets if asset.get('name')==self.helper_asset_name]
        if len(matches)!=1:
            raise RuntimeError('The latest HV2PVE release does not contain '+self.helper_asset_name+'; publish a versioned helper release first')
        asset=matches[0]
        digest=asset.get('digest')
        if not isinstance(digest,str) or not digest.startswith('sha256:') or len(digest)!=71:
            raise RuntimeError('GitHub did not provide a SHA256 release-asset digest for the native helper')
        expected=digest[7:].lower()
        if any(character not in '0123456789abcdef' for character in expected):
            raise RuntimeError('GitHub returned an invalid native helper digest')
        url=asset.get('browser_download_url','')
        parsed=urlparse(url)
        if (parsed.scheme!='https' or parsed.netloc!='github.com' or
                not parsed.path.startswith('/Jestel2/hv2pve/releases/download/') or
                parsed.path.rsplit('/',1)[-1]!=self.helper_asset_name or parsed.query or parsed.fragment):
            raise RuntimeError('The native helper release asset URL is outside the canonical repository')
        size=asset.get('size')
        if type(size) is not int or not 2<=size<=128*1024*1024:
            raise RuntimeError('GitHub returned an invalid native helper size')
        return url,expected,size

    def download_native_helper(self,url,expected,expected_size):
        """Cache and hash-check the x64 helper for the direct SSH transport."""
        download=Path(self.workspace.root/'downloads')
        download.mkdir(mode=0o700,parents=True,exist_ok=True)
        cached=download/(self.helper_asset_name+'-'+expected)
        if cached.exists():
            digest=hashlib.sha256()
            with cached.open('rb') as package:
                while block:=package.read(1024*1024):digest.update(block)
            with cached.open('rb') as executable:signature=executable.read(2)
            if (digest.hexdigest()==expected and cached.stat().st_size==expected_size
                    and signature==b'MZ'):return cached
            cached.unlink()
        fd,name=tempfile.mkstemp(prefix='hv2pve-rct-',suffix='.exe',dir=download)
        target=Path(name)
        actual=hashlib.sha256();total=0
        try:
            request=urllib.request.Request(url,headers={'User-Agent':'HV2PVE-console','Accept':'application/octet-stream'})
            with os.fdopen(fd,'wb') as output,urllib.request.urlopen(request,timeout=60) as response:
                while block:=response.read(1024*1024):
                    total+=len(block)
                    if total>expected_size:raise ValueError('Native helper release asset exceeds its published size')
                    output.write(block);actual.update(block)
                output.flush();os.fsync(output.fileno())
            with target.open('rb') as executable:signature=executable.read(2)
            if total!=expected_size or signature!=b'MZ':raise ValueError('Downloaded native helper size or executable signature differs')
            if actual.hexdigest()!=expected:raise ValueError('Downloaded native helper SHA256 differs from GitHub release metadata')
            target.replace(cached)
            return cached
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def transfer(self,connection,remote,target,metadata,manifest_name):
        def verified(path):
            return path.stat().st_size==metadata['length'] and file_hash(path)==metadata['sha256']
        if target.is_symlink():raise ValueError('Symlink artifact rejected')
        if target.exists():
            if verified(target):return
            raise ValueError('Retained artifact hash differs; preserve and inspect it')
        capacity.require_transfer(self.workspace.root,metadata['length'])
        partial=target.with_suffix(target.suffix+'.part')
        if partial.exists():
            if partial.is_symlink():raise ValueError('Symlink transfer rejected')
            if verified(partial):partial.replace(target);return
            partial.rename(partial.with_name(partial.name+'.retained-'+str(uuid.uuid4())))
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_suffix(target.suffix+'.part')
        settings=connection.settings()
        if settings['source_mode']=='ssh':
            host,user,port=connection.endpoint('hyperv');connection.ssh_base('hyperv')
            Connections.checked(['scp','-P',str(port),'-i',str(connection.identity),'-o','IdentitiesOnly=yes',
                                 '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                                 '-o','UserKnownHostsFile='+str(connection.known_hosts),
                                 f'{user}@{host}:'+remote.replace('\\','/'),str(temporary)],86400)
        else:
            # The optional nested-lab adapter uses an explicitly configured
            # read-only artifact service. It publishes only captured outputs;
            # direct SSH installations use SCP and need no HTTP media service.
            if not settings['artifact_url'] or not settings['artifact_manifest']:
                raise ValueError('Configure nested source artifact origin and manifest')
            q=connection.literal;manifest=settings['artifact_manifest']
            connection.powershell('$m=Get-Content -LiteralPath '+q(manifest)+' -Raw|ConvertFrom-Json;$m|Add-Member -NotePropertyName '+q(manifest_name)+' -NotePropertyValue '+q(remote)+' -Force;$m|ConvertTo-Json -Depth 8|Set-Content -LiteralPath '+q(manifest)+' -Encoding utf8')
            with urllib.request.urlopen(settings['artifact_url']+'/'+manifest_name,timeout=60) as incoming,temporary.open('xb') as output:
                while block:=incoming.read(4194304):output.write(block)
                output.flush();os.fsync(output.fileno())
        digest=hashlib.sha256()
        with temporary.open('rb') as source:
            while block:=source.read(4194304):digest.update(block)
        if digest.hexdigest()!=metadata['sha256'] or temporary.stat().st_size!=metadata['length']:
            raise ValueError('Transfer size or SHA256 differs; partial retained')
        temporary.replace(target)

    def run(self,record,body,settings,environment,key,parent=None):
        connection=Connections(self.workspace.root,lambda:environment)
        connection.settings=lambda:settings
        try:
            previous=getattr(self.current,'record',None)
            self.current.parent=parent
            self.current.record=record
            record.update(status='RUNNING',started_at=utc_now());self.stage(record,'Checking connections')
            if parent is None:self.management.checkpoint(record)
            action=body['action']
            if action=='start-run':
                result=guided_run.execute(self,record,settings,environment,key)
            elif action=='test-connections':
                node=connection.pve(['hostname','-s']).strip()
                source=json.loads(connection.powershell('[Console]::Write((@{host=$env:COMPUTERNAME;vmms=(Get-Service vmms).Status.ToString();helper=(Test-Path -LiteralPath '+connection.literal(settings['native_helper'])+')}|ConvertTo-Json -Compress))'))
                if node!=environment['proxmox_node'] or source['vmms']!='Running':raise ValueError('Node identity or Hyper-V VMMS readiness failed')
                result={'proxmox_node':node,'source':source,'checked_at':utc_now(),
                        'note':None if source['helper'] else 'Connections are ready; run Install source tools to provision the native RCT helper.'}
            elif action=='discover':
                result=connection.discover();atomic_json(self.workspace.inventory_file,result)
            elif action=='prepare-source':
                self.stage(record,'Installing and hashing source tools');result=self.install_source(connection,record)
            else:
                migration=body['migration_id'];state=self.workspace.state(migration)
                state_path=self.workspace.states/(migration+'.json')
                case=self.workspace.root/'artifacts'/migration
                case.mkdir(parents=True,exist_ok=True)
                if state.source.get('disk_count',len(state.source.get('disks',[])))!=1:
                    raise ValueError('Console migration execution currently requires one source disk')
                if state.source.get('console_environment') and state.source['console_environment']!=environment:
                    raise ValueError('This migration belongs to another saved environment')
                q=connection.literal
                connection.powershell('if((Get-VM -Name '+q(state.source['vm_name'])+').Id.ToString() -ne '+q(state.source['vm_id'])+'){throw "Source identity changed"}')
                lifecycle=Lifecycle(self,connection,record,state_path)
                if action in LIFECYCLE_ACTIONS:
                    result=lifecycle.execute(action,body)
                elif action=='inspect-recovery':
                    result=self.inspect_recovery(connection,body,lifecycle)
                elif action=='resolve-baseline-failure':
                    result=self.resolve_baseline_failure(connection,body,lifecycle,record)
                elif action=='select-guest-profile':
                    if state.phase not in {'DISCOVERED','BASELINE_READY'} or state.destination.get('proxmox_vmid'):
                        raise ValueError('Choose the guest profile before creating the destination')
                    profile=body.get('guest_profile')
                    if profile not in PROFILES:raise ValueError('Choose a supported guest profile')
                    def select_profile(current):
                        current.source['guest_profile']=profile
                        current.record_event('console_guest_profile_selected',profile=profile)
                    lifecycle.save(select_profile)
                    result={'guest_profile':profile}
                elif action=='preflight':
                    inventory=connection.discover();atomic_json(self.workspace.inventory_file,inventory)
                    result=self.workspace.preflight(migration);result['note']='Live SSH discovery completed; guest preparation and application checks remain explicit gates.'
                    ready=all(c['passed'] for c in result['checks'] if c['name']!='Baseline')
                    lifecycle.checkpoint('preflight',{'passed':ready})
                elif action=='baseline':
                    completed=next((e for e in state.history if e['event']=='console_baseline_captured' and e.get('details',{}).get('job_id')==record['id']),None)
                    if state.phase!='DISCOVERED' and not completed:raise ValueError('Baseline capture requires DISCOVERED state')
                    proof=state.cutover.get('checkpoints',{}).get('preflight',{})
                    if not proof.get('passed'):raise ValueError('Pass live preflight before capturing a baseline')
                    capacity.require(self.workspace.root,state,'baseline',self.reserved_by_others(record))
                    export_root=self.baseline_export_root(record,settings)
                    root=export_root+'\\'+migration
                    script='& '+q(settings['source_tools']+'\\hyperv\\scripts\\console-baseline.ps1')+' -VMName '+q(state.source['vm_name'])+' -VMId '+q(state.source['vm_id'])+' -MigrationId '+q(migration)+' -ExportRoot '+q(export_root)+' -Helper '+q(settings['native_helper'])+' -Consistency '+q(body.get('consistency','ApplicationConsistent'))
                    self.stage(record,'Exporting and flattening frozen source baseline')
                    self.source_task(connection,record,script,settings['source_exports']+'\\jobs')
                    baseline=self.read_source(connection,root+'\\state.json');flat=self.read_source(connection,root+'\\flat.json')
                    if baseline['migration_id']!=migration or baseline['source']['vm_id'].lower()!=state.source['vm_id'].lower():raise ValueError('Baseline source identity differs')
                    atomic_json(case/'baseline.json',baseline)
                    self.stage(record,'Transferring and hashing baseline')
                    self.transfer(connection,flat['path'],case/'seed/baseline.vhdx',flat,migration+'-baseline.vhdx')
                    imported=MigrationState.from_hyperv_baseline(baseline)
                    imported.source.update(guest_profile=state.source.get('guest_profile'),console_environment=environment)
                    imported.destination['name']=state.destination.get('name')
                    imported.cutover['checkpoints']=state.cutover.get('checkpoints',{})
                    imported.history=state.history+imported.history
                    imported.record_event('console_baseline_captured',sha256=flat['sha256'],job_id=record['id'])
                    imported.save(state_path);result={'sha256':flat['sha256'],'bytes':flat['length']}
                elif action=='seed':
                    profile=state.source.get('guest_profile')
                    if profile not in PROFILES:raise ValueError('Select a supported guest profile')
                    checks=set(body.get('checks',[]))
                    if checks!=set(PROFILES[profile].checks):raise ValueError('Explicitly confirm every required guest preparation check')
                    # Current maintained importer uses raw disks and requires
                    # pristine snapshots. Reject NFS/directory raw before VM
                    # allocation rather than discovering this after import.
                    storage=json.loads(connection.pve(['pvesh','get','/storage/'+environment['storage'],'--output-format','json']))
                    if storage.get('type') not in {'rbd','zfspool','lvmthin'}:
                        raise ValueError('This raw-disk workflow requires snapshot-capable RBD, ZFS or LVM-thin storage; NFS/directory qcow2 support is not implemented')
                    self.stage(record,'Importing and verifying destination disk')
                    args=['seed','--state',state_path,'--storage',environment['storage'],'--test-vnet',environment['test_vnet'],
                          '--production-vnet',environment['production_vnet'],'--export-root',case/'seed','--staging-root',settings['staging_root'],
                          '--guest-profile',profile,'--destination-name',state.destination.get('name') or state.source['vm_name'],
                          '--keep-failed-vm',*self.remote_flags(connection)]
                    for check in sorted(checks):args+=['--confirm-guest-check',check]
                    result={'output':self.cli(*args)}
                elif action in {'sync','final-sync'}:
                    result=self.synchronize(connection,record,state_path,case,action=='final-sync')
                elif action=='mark-tested':
                    if state.phase!='SEEDED':raise ValueError('Record isolated validation after seeding the destination')
                    if state.destination.get('powered_on'):
                        raise ValueError('Stop the isolated destination before recording validation')
                    # Browser state can be stale or bypassed. Verify live power,
                    # network and disk ownership before starting any CLI step.
                    lifecycle.check_pair(destination_state='stopped',bridge=state.destination['test_vnet'])
                    lifecycle.require_guest()
                    if set(body.get('checks',[]))!={'guest-boot','application'}:raise ValueError('Confirm actual boot and application verification')
                    result={'output':self.cli('mark-tested','--state',state_path,'--guest-boot-verified','--application-verified')}
                else:
                    if action in {'test-start','test-stop'} and state.phase not in {'SEEDED','TESTED','SYNCING','CUTOVER_READY'}:
                        raise ValueError('Isolated test controls are unavailable during cutover or rollback')
                    lifecycle.destination()
                    if parent and action in {'test-start','test-stop'}:
                        # Adoption checks live identity/network/power. A running
                        # existing clone is not blindly started a second time.
                        _,destination=lifecycle.check_pair(bridge=state.destination['test_vnet'])
                        wanted='running' if action=='test-start' else 'stopped'
                        if destination['status']==wanted:
                            lifecycle.save(lambda s:s.destination.update(powered_on=wanted=='running'))
                            result={'observed':wanted}
                        else:
                            self.stage(record,'Running '+action);result={'output':self.cli(action,'--state',state_path,*self.remote_flags(connection))}
                    else:
                        self.stage(record,'Running '+action);result={'output':self.cli(action,'--state',state_path,*self.remote_flags(connection))}
            record.update(status='WAITING' if record['status']=='WAITING' else 'SUCCEEDED',result=result,recovery_required=False)
        except Cancelled as error:
            record.update(status='CANCELLED',stage=str(error),recovery_required=False)
        except Exception as error:
            rejection=self.validation_rejection(record)
            record.update(status='FAILED',error=str(error)[-3000:],
                          recovery_required=bool(record.get('guided') or record.get('source_task') or record.get('effects') or record.get('cli_steps')) and not rejection)
            if rejection:
                record.update(error=rejection['message'],recovery_resolved=rejection)
        finally:
            # Serialize final publication with cancellation of a waiting run;
            # either ordering retains the stop request and the operation result.
            with self.mutex:
                if parent is None and record['status'] in {'SUCCEEDED','WAITING'} and self.management.requested(record):
                    record.update(status='CANCELLED',recovery_required=False)
                if record['status']!='WAITING':record['finished_at']=utc_now()
                label=('Cancelled at an operation boundary; completed work retained' if record['status']=='CANCELLED'
                       else record['stage'] if record['status']=='WAITING' else record['status'].title())
                self.stage(record,label)
                self.current.record=previous if parent else None
                self.current.parent=None
                if not parent:self.active.discard(key)

    def baseline_export_root(self, record, settings):
        """New attempts get distinct roots; resumed legacy tasks keep theirs.

        Failed exports and source receipts are evidence. A retry must never
        overwrite them or collide with the previous attempt's directory.
        """
        if not record.get('baseline_export_root'):
            root=settings['source_exports']
            if not record.get('source_task'):
                root+='\\attempts\\'+record['id']
            record['baseline_export_root']=root
            self.stage(record,'Saving baseline attempt location')
        return record['baseline_export_root']

    def rejected_baseline_proof(self, connection, old, state, receipt):
        """Recognize only an explicit consistency rejection with completed cleanup.

        Receipts alone do not authorize clearing recovery. Verify the exact
        task is idle, the rejected provider point is absent, no accepted source
        manifests exist, and no destination or controller disk work began.
        All exported files/tasks are retained; this method is read-only.
        """
        if (old.get('action')!='baseline' or old.get('status') not in {'FAILED','INTERRUPTED'}
                or old.get('cli_steps') or old.get('effects') or state.phase!='DISCOVERED'
                or state.baseline or state.destination.get('proxmox_vmid') or state.destination.get('disk_map')
                or state.sync.get('authoritative_reference_point') or state.sync.get('pending_reference_point')
                or state.sync.get('sequence') or state.sync.get('disks')):
            return None
        task=old.get('source_task') or {}
        if not receipt or receipt.get('status')!='FAILED' or receipt.get('nonce')!=old['id'] or task.get('nonce')!=old['id']:
            return None
        if old.get('settings')!=connection.settings() or old.get('environment')!=self.workspace.environment():
            raise ValueError('Restore the failed job’s original connection and environment before resolving it')
        match=re.fullmatch(r"Recovery conversion returned an unusable point \(required consistency 'ApplicationConsistent' but provider reported level 2\); reference point '(Microsoft:[0-9A-Fa-f-]{36})' was removed\.",receipt.get('error',''))
        if not match or old.get('request',{}).get('consistency','ApplicationConsistent')!='ApplicationConsistent':
            return None
        reference=match.group(1);q=connection.literal
        root=old.get('baseline_export_root',old['settings']['source_exports'])+'\\'+state.migration_id
        script='$t=Get-ScheduledTask -TaskName '+q(task['task'])+' -ErrorAction Stop;'
        script+='$points=@(Get-CimInstance -Namespace root/virtualization/v2 -ClassName Msvm_VirtualSystemReferencePoint -ErrorAction Stop|Where-Object {$_.InstanceID -eq '+q(reference)+'});'
        script+='@{task_state=$t.State.ToString();reference_present=($points.Count -gt 0);state_present=(Test-Path -LiteralPath '+q(root+'\\state.json')+');flat_present=(Test-Path -LiteralPath '+q(root+'\\flat.json')+')}|ConvertTo-Json -Compress'
        proof=json.loads(connection.powershell(script))
        if proof['task_state']!='Ready' or proof['reference_present'] or proof['state_present'] or proof['flat_present']:
            raise ValueError('Failed baseline still has active or accepted capture state; manual recovery required')
        return {'kind':'baseline-consistency-rejected','reference_point':reference,'observed_at':utc_now(),
                'message':'Application consistency was requested; the provider returned crash consistency. The failed export is retained. A new capture requires a new explicit consistency choice.'}

    def resolve_baseline_failure(self, connection, body, lifecycle, record):
        """Acknowledge a verified rejection without rerunning or deleting it."""
        identifier=str(uuid.UUID(body['recovery_job']));path=self.directory/(identifier+'.json')
        old=json.loads(path.read_text())
        if old.get('migration_id')!=body['migration_id'] or not old.get('recovery_required'):
            raise ValueError('Select this migration’s unresolved failed baseline')
        lifecycle.source()  # Exact live source GUID/name must still match.
        receipt=self.read_source(connection,old['source_task']['receipt'])
        proof=self.rejected_baseline_proof(connection,old,lifecycle.state(),receipt)
        if not proof:raise ValueError('Only a verified consistency rejection can be acknowledged here')
        resolution={**proof,'resolved_at':utc_now(),'resolution_job':record['id']}
        # Checkpoint first: if interrupted here, the original blocker remains
        # and resolving again is safe; no remote work is submitted by this action.
        lifecycle.checkpoint('baseline-capture-rejected',{'passed':False,'job_id':identifier,'kind':proof['kind']})
        old.update(recovery_required=False,recovery_resolved=resolution,source_terminal_failure=True)
        atomic_json(path,old)
        return resolution

    def validation_rejection(self, record):
        """Identify the exact mark-tested precondition that precedes all writes.

        A failed CLI is normally ambiguous. This one operation has a known
        read-only rejection before state.save and never invokes a hypervisor.
        Match its owned request hash, exact argv and completed exit receipt.
        Never infer this from the human-readable job error or a missing receipt.
        Legacy receipts are supported so inspection can release existing jobs.
        """
        if record.get('action')!='mark-tested' or record.get('effects') or record.get('source_task'):
            return None
        steps=record.get('cli_steps') or {}
        if len(steps)!=1:return None
        identity=next(iter(steps))
        if not re.fullmatch('[0-9a-f]{24}',identity):return None
        try:
            identifier=str(uuid.UUID(record['id']))
            migration=str(uuid.UUID(record['migration_id']))
            root=self.directory/identifier
            request=json.loads((root/(identity+'.request.json')).read_text())
            receipt=json.loads((root/(identity+'.result.json')).read_text())
            argv=request['argv']
            if len(argv)!=7 or argv[0]!='python3' or Path(argv[1]).name!='hv2pve.py':return None
            if argv[2:]!=['mark-tested','--state',str(self.workspace.states/(migration+'.json')),
                          '--guest-boot-verified','--application-verified']:return None
            if hashlib.sha256(json.dumps(argv).encode()).hexdigest()[:24]!=identity:return None
            if receipt.get('returncode')!=2 or receipt.get('uncertain') or receipt.get('stdout'):return None
            if receipt.get('stderr','').strip()!='ERROR: stop the isolated destination before marking the test complete':return None
        except (OSError,ValueError,KeyError,TypeError):
            return None
        return {'kind':'validation-precondition','resolved_at':utc_now(),
                'message':'Validation was not recorded because the isolated destination was running. Stop the isolated test, then confirm validation again.'}

    def inspect_recovery(self, connection, body, lifecycle):
        identifier=str(uuid.UUID(body['recovery_job']))
        path=self.directory/(identifier+'.json');old=json.loads(path.read_text())
        if old['migration_id']!=body['migration_id'] or old['status'] not in {'FAILED','INTERRUPTED'}:
            raise ValueError('Select a stopped failed/interrupted job for this migration')
        if old.get('guided'):
            # Inspect the retained child, never the parent as though it owned a
            # capture nonce or disk receipt. Completed guard failures need a
            # corrected plan rather than replaying successful stages.
            plan=old['guided'];step=plan['steps'][plan['cursor']]
            if not step.get('job_id'):raise ValueError('Run stopped before stage linkage; inspect the retained job journal')
            child=json.loads((self.directory/(step['job_id']+'.json')).read_text())
            if child['status'] in {'FAILED','INTERRUPTED'}:
                result=self.inspect_recovery(connection,{'migration_id':body['migration_id'],'recovery_job':child['id']},lifecycle)
                child=json.loads((self.directory/(child['id']+'.json')).read_text())
                old['source_terminal_failure']=bool(child.get('source_terminal_failure') or child.get('recovery_resolved'))
            else:
                lifecycle.source()
                if lifecycle.state().destination.get('proxmox_vmid'):lifecycle.destination()
                failed_guard=(step['action']=='preflight' and not all(c['passed'] for c in child['result']['checks'] if c['name']!='Baseline')) or (step['action']=='inspect-guest' and not child['result'].get('passed'))
                old['source_terminal_failure']=bool(failed_guard)
                result={'stage':step['action'],'error':old.get('error'),'note':'The stage completed but its validation gate failed. Preserve its results for corrective recovery.'}
            old['recovery_inspected_at']=utc_now();atomic_json(path,old)
            return {'run':old['id'],'stage_job':child['id'],'inspection':result}
        source=lifecycle.source();state=lifecycle.state()
        destination=lifecycle.destination() if state.destination.get('proxmox_vmid') else None
        task=old.get('source_task');receipt=self.read_source(connection,task['receipt']) if task else None
        if receipt and receipt.get('nonce')!=old['id']:
            raise ValueError('Source receipt belongs to another submission')
        old['source_terminal_failure']=bool(receipt and receipt.get('status')=='FAILED')
        rejection=self.validation_rejection(old)
        if rejection:
            # Only the rejected request is resolved. The destination is not
            # stopped and guest/application attestations are not accepted here.
            lifecycle.checkpoint('isolated-validation-rejected',{'passed':False,'job_id':identifier})
            old.update(recovery_required=False,recovery_resolved=rejection)
        old['recovery_resolution']=rejection or self.rejected_baseline_proof(connection,old,state,receipt)
        old['recovery_inspected_at']=utc_now();atomic_json(path,old)
        lifecycle.save(lambda current: current.source.update(state=source['state']))
        return {'source':source,'destination':destination,'source_receipt':receipt,
                'resolution':old['recovery_resolution'],
                'checkpoints':self.public_job(old)['checkpoints'],
                'note':rejection['message'] if rejection else 'Resume reuses the original task, frozen artifacts and completed CLI receipts. Ambiguous or failed disk writes stay blocked; no automatic replay.'}

    def synchronize(self, connection, record, state_path, case, final=False):
        state=MigrationState.load(state_path);lifecycle=Lifecycle(self,connection,record,state_path)
        if final:
            if state.phase!='CUTOVER_IN_PROGRESS' or not state.cutover.get('source_stopped_at_utc') or state.cutover.get('destination_writes_possible'):
                raise ValueError('Final sync requires confirmed source shutdown before any destination activation')
            lifecycle.check_pair('Off','stopped',state.destination['test_vnet'])
        else:
            if state.phase not in {'TESTED','SYNCING'}:raise ValueError('Sync requires a tested destination')
            lifecycle.check_pair(destination_state='stopped',bridge=state.destination['test_vnet'])
        capacity.require(self.workspace.root,state,'sync',self.reserved_by_others(record))
        capture=record.get('sync_input')
        if not capture:
            capture={'sequence':int(state.sync['sequence'])+1,'base':state.sync['authoritative_reference_point']}
            record['sync_input']=capture;self.stage(record,'Preparing synchronization checkpoint')
        sequence=capture['sequence'];settings=connection.settings();q=connection.literal
        root=settings['source_exports']+'\\'+state.migration_id+'\\cycle'+str(sequence)
        script='& '+q(settings['source_tools']+'\\hyperv\\scripts\\native-sync.ps1')+' -VMName '+q(state.source['vm_name'])+' -MigrationId '+q(state.migration_id)+' -BaseReferencePointInstanceID '+q(capture['base'])+' -DiskId disk0 -Sequence '+str(sequence)+' -OutputDirectory '+q(root)+' -RctExecutable '+q(settings['native_helper'])
        self.stage(record,'Capturing frozen native RCT delta');self.source_task(connection,record,script,settings['source_exports']+'\\jobs')
        metadata=self.read_source(connection,root+'\\delta.json');receipt=self.read_source(connection,root+'\\reference.json')
        folder=case/('cycle'+str(sequence));folder.mkdir(exist_ok=True)
        self.stage(record,'Transferring and verifying frozen delta')
        for filename in ['delta.json','reference.json','delta.bin']:
            info=json.loads(connection.powershell('[Console]::Write((@{sha256=(Get-FileHash -LiteralPath '+q(root+'\\'+filename)+' -Algorithm SHA256).Hash.ToLowerInvariant();length=(Get-Item -LiteralPath '+q(root+'\\'+filename)+').Length}|ConvertTo-Json -Compress))'))
            self.transfer(connection,root+'\\'+filename,folder/filename,info,state.migration_id+'-cycle'+str(sequence)+'-'+filename)
        if final:lifecycle.check_pair('Off','stopped',state.destination['test_vnet'])
        self.cli('ingest-sync','--state',state_path,'--input',folder/'delta.json')
        self.stage(record,'Applying ranges and verifying the entire destination disk')
        self.cli('apply-proxmox-delta','--state',state_path,'--disk-index','0','--metadata',folder/'delta.json',
                 '--payload',folder/'delta.bin','--reference-receipt',folder/'reference.json',*self.remote_flags(connection))
        self.cli('register-sync','--state',state_path,'--sequence',sequence,'--reference-point',receipt['instance_id'],'--verified','--bundle',folder)
        if final:
            lifecycle.check_pair('Off','stopped',state.destination['test_vnet'])
            self.cli('mark-final-sync','--state',state_path,'--verified')
            lifecycle.checkpoint('final-sync-verified',{'full_sha256':receipt['full_sha256'],'sequence':sequence})
        return {'sequence':sequence,'reference_point':receipt['instance_id'],'full_sha256':receipt['full_sha256'],'bytes':metadata['payload_size']}
