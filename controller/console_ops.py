"""Owned UI jobs that drive discovery, source capture and the maintained CLI.

The HTTP layer authenticates one operator before submission. Job inputs select
an action and owned migration; scripts, state paths and transfers are generated
server-side. Request IDs make uncertain submissions idempotent. A singleton
worker and per-migration leases reject overlapping work. Restarted jobs become
INTERRUPTED, never silently replayed. Production cutover is not exposed here.
"""
from concurrent.futures import ThreadPoolExecutor
import base64
import fcntl
import hashlib
import json
import os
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


class ConsoleJobs:
    actions={'discover','test-connections','prepare-source','preflight','baseline','seed','sync','test-start','test-stop','mark-tested'}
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
        for path in self.directory.glob('*.json'):
            record=json.loads(path.read_text())
            if record['status'] in {'QUEUED','RUNNING'}:
                record.update(status='INTERRUPTED',error='Worker restarted; inspect source and destination before retrying',finished_at=utc_now())
                atomic_json(path,record)

    def close(self):
        self.pool.shutdown(wait=True);os.close(self.lease)

    def list(self):
        return sorted([json.loads(p.read_text()) for p in self.directory.glob('*.json')],key=lambda j:j['created_at'],reverse=True)[:100]

    def submit(self,payload):
        if not isinstance(payload,dict) or set(payload)-{'action','migration_id','request_id','consistency','checks'}:
            raise ValueError('Unknown job fields')
        action=payload.get('action')
        if action not in self.actions:raise ValueError('Unsupported console action')
        body={k:v for k,v in payload.items() if k!='request_id'}
        request_id=str(uuid.UUID(payload['request_id']))
        migration=body.get('migration_id')
        environment_action=action in {'discover','test-connections','prepare-source'}
        if environment_action and migration:raise ValueError('Environment job must not select a migration')
        if not environment_action:self.workspace.state(migration)
        if 'consistency' in body and action!='baseline':raise ValueError('Consistency is only used by baseline')
        if body.get('consistency','ApplicationConsistent') not in {'ApplicationConsistent','CrashConsistent'}:raise ValueError('Unknown consistency')
        if 'checks' in body and action not in {'seed','mark-tested'}:raise ValueError('Checks are not used by this operation')
        if not isinstance(body.get('checks',[]),list) or any(not isinstance(c,str) for c in body.get('checks',[])):raise ValueError('Invalid preparation checks')
        digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
        with self.mutex:
            for old in self.list():
                if old['request_id']==request_id:
                    if old['digest']!=digest:raise ValueError('Request ID belongs to another operation')
                    return old
            key=migration or 'environment'
            if key in self.active or (environment_action and self.active) or 'environment' in self.active:
                raise ValueError('A conflicting job is already running')
            record={'id':str(uuid.uuid4()),'request_id':request_id,'digest':digest,'migration_id':migration,
                    'action':action,'status':'QUEUED','stage':'Queued','created_at':utc_now(),'error':None}
            # Freeze placement at submission; future environment edits cannot
            # redirect an already-running job to a different hypervisor.
            settings=self.connections.settings();environment=self.workspace.environment()
            atomic_json(self.directory/(record['id']+'.json'),record)
            submitted=dict(record);self.active.add(key)
            self.pool.submit(self.run,record,body,settings,environment,key)
            return submitted

    def stage(self,record,text):
        record.update(stage=text);atomic_json(self.directory/(record['id']+'.json'),record)

    def cli(self,*args):
        path=Path(__file__).with_name('hv2pve.py')
        result=subprocess.run(['python3',str(path),*map(str,args)],capture_output=True,text=True,timeout=86400)
        if result.returncode:raise RuntimeError(result.stderr[-3000:] or result.stdout[-3000:])
        return result.stdout[-8192:]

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
        task='HV2PVE-Console-'+record['id']
        file=root+'\\job-'+record['id']+'.ps1'
        status=root+'\\job-'+record['id']+'.json'
        # Contains operations only. Credentials and session tokens never enter
        # source scripts, task arguments, job records or logs.
        wrapper="$ErrorActionPreference='Stop';try{"+script+";@{status='SUCCEEDED'}|ConvertTo-Json|Set-Content -LiteralPath "+q(status)+" -Encoding utf8}catch{@{status='FAILED';error=$_.Exception.Message}|ConvertTo-Json|Set-Content -LiteralPath "+q(status)+" -Encoding utf8;throw}"
        encoded=base64.b64encode(wrapper.encode()).decode()
        connection.powershell('New-Item -ItemType Directory -Path '+q(root)+' -Force|Out-Null;[IO.File]::WriteAllBytes('+q(file)+',[Convert]::FromBase64String('+q(encoded)+'));$a=New-ScheduledTaskAction -Execute powershell.exe -Argument '+q('-NoProfile -ExecutionPolicy Bypass -File "'+file+'"')+';$p=New-ScheduledTaskPrincipal -UserId SYSTEM -LogonType ServiceAccount -RunLevel Highest;Register-ScheduledTask -TaskName '+q(task)+' -Action $a -Principal $p|Out-Null;Start-ScheduledTask -TaskName '+q(task))
        deadline=time.monotonic()+86400
        while time.monotonic()<deadline:
            outcome=self.read_source(connection,status)
            if outcome:
                if outcome.get('status')!='SUCCEEDED':raise RuntimeError(outcome.get('error','Source operation failed'))
                connection.powershell('Unregister-ScheduledTask -TaskName '+q(task)+' -Confirm:$false')
                return
            time.sleep(5)
        raise TimeoutError('Source task still pending; inspect retained task '+task)

    def install_source(self,connection,record):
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
        self.stage(record,'Resolving and verifying Windows x64 helper release')
        helper_url,helper_hash,helper_size=self.native_helper_release()
        helper_path=connection.settings()['native_helper']
        remote_temp=helper_path+'.'+record['id']+'.tmp'
        q=connection.literal
        connection.powershell("if([Environment]::Is64BitOperatingSystem -ne $true){throw 'The native RCT helper requires 64-bit Windows'};New-Item -ItemType Directory -Path (Split-Path "+q(helper_path)+") -Force|Out-Null")
        existing=connection.powershell("if(Test-Path -LiteralPath "+q(helper_path)+"){[Console]::Write((Get-FileHash -LiteralPath "+q(helper_path)+" -Algorithm SHA256).Hash.ToLowerInvariant())}").strip()
        helper=None
        if existing!=helper_hash:
            if connection.settings()['source_mode']=='ssh':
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
                'native_helper_changed':existing!=helper_hash,'helper_transport':'verified appliance SCP' if helper is not None else 'already current'}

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
        if target.exists() or target.with_suffix(target.suffix+'.part').exists():raise ValueError('Existing transfer requires inspection')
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

    def run(self,record,body,settings,environment,key):
        connection=Connections(self.workspace.root,lambda:environment)
        connection.settings=lambda:settings
        try:
            record.update(status='RUNNING',started_at=utc_now());self.stage(record,'Checking connections')
            action=body['action']
            if action=='test-connections':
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
                if action=='preflight':
                    inventory=connection.discover();atomic_json(self.workspace.inventory_file,inventory)
                    result=self.workspace.preflight(migration);result['note']='Live SSH discovery completed; guest preparation and application checks remain explicit gates.'
                elif action=='baseline':
                    if state.phase!='DISCOVERED':raise ValueError('Baseline capture requires DISCOVERED state')
                    root=settings['source_exports']+'\\'+migration
                    script='& '+q(settings['source_tools']+'\\hyperv\\scripts\\console-baseline.ps1')+' -VMName '+q(state.source['vm_name'])+' -VMId '+q(state.source['vm_id'])+' -MigrationId '+q(migration)+' -ExportRoot '+q(settings['source_exports'])+' -Helper '+q(settings['native_helper'])+' -Consistency '+q(body.get('consistency','ApplicationConsistent'))
                    self.stage(record,'Exporting and flattening frozen source baseline')
                    self.source_task(connection,record,script,settings['source_exports']+'\\jobs')
                    baseline=self.read_source(connection,root+'\\state.json');flat=self.read_source(connection,root+'\\flat.json')
                    if baseline['migration_id']!=migration or baseline['source']['vm_id'].lower()!=state.source['vm_id'].lower():raise ValueError('Baseline source identity differs')
                    atomic_json(case/'baseline.json',baseline)
                    self.stage(record,'Transferring and hashing baseline')
                    self.transfer(connection,flat['path'],case/'seed/baseline.vhdx',flat,migration+'-baseline.vhdx')
                    imported=MigrationState.from_hyperv_baseline(baseline)
                    imported.source.update(guest_profile=state.source.get('guest_profile'),console_environment=environment)
                    imported.history=state.history+imported.history
                    imported.record_event('console_baseline_captured',sha256=flat['sha256'])
                    imported.save(state_path);result={'sha256':flat['sha256'],'bytes':flat['length']}
                elif action=='seed':
                    profile=state.source.get('guest_profile')
                    if profile not in PROFILES:raise ValueError('Select a supported guest profile')
                    checks=set(body.get('checks',[]))
                    if checks!=set(PROFILES[profile].checks):raise ValueError('Explicitly confirm every required guest preparation check')
                    self.stage(record,'Importing and verifying destination disk')
                    args=['seed','--state',state_path,'--storage',environment['storage'],'--test-vnet',environment['test_vnet'],
                          '--production-vnet',environment['production_vnet'],'--export-root',case/'seed','--staging-root',settings['staging_root'],
                          '--guest-profile',profile,'--keep-failed-vm',*self.remote_flags(connection)]
                    for check in sorted(checks):args+=['--confirm-guest-check',check]
                    result={'output':self.cli(*args)}
                elif action=='sync':
                    if state.phase not in {'TESTED','SYNCING'}:raise ValueError('Sync requires a tested destination')
                    sequence=int(state.sync['sequence'])+1;root=settings['source_exports']+'\\'+migration+'\\cycle'+str(sequence)
                    script='& '+q(settings['source_tools']+'\\hyperv\\scripts\\native-sync.ps1')+' -VMName '+q(state.source['vm_name'])+' -MigrationId '+q(migration)+' -BaseReferencePointInstanceID '+q(state.sync['authoritative_reference_point'])+' -DiskId disk0 -Sequence '+str(sequence)+' -OutputDirectory '+q(root)+' -RctExecutable '+q(settings['native_helper'])
                    self.stage(record,'Capturing frozen native RCT delta');self.source_task(connection,record,script,settings['source_exports']+'\\jobs')
                    metadata=self.read_source(connection,root+'\\delta.json');receipt=self.read_source(connection,root+'\\reference.json')
                    folder=case/('cycle'+str(sequence));folder.mkdir()
                    self.stage(record,'Transferring and validating delta bundle')
                    for filename in ['delta.json','reference.json','delta.bin']:
                        info=json.loads(connection.powershell('[Console]::Write((@{sha256=(Get-FileHash -LiteralPath '+q(root+'\\'+filename)+' -Algorithm SHA256).Hash.ToLowerInvariant();length=(Get-Item -LiteralPath '+q(root+'\\'+filename)+').Length}|ConvertTo-Json -Compress))'))
                        self.transfer(connection,root+'\\'+filename,folder/filename,info,migration+'-cycle'+str(sequence)+'-'+filename)
                    self.cli('ingest-sync','--state',state_path,'--input',folder/'delta.json')
                    self.stage(record,'Restoring pristine disk, applying ranges and verifying full disk')
                    self.cli('apply-proxmox-delta','--state',state_path,'--disk-index','0','--metadata',folder/'delta.json',
                             '--payload',folder/'delta.bin','--reference-receipt',folder/'reference.json',*self.remote_flags(connection))
                    self.cli('register-sync','--state',state_path,'--sequence',sequence,'--reference-point',receipt['instance_id'],'--verified','--bundle',folder)
                    result={'sequence':sequence,'reference_point':receipt['instance_id'],'full_sha256':receipt['full_sha256'],'bytes':metadata['payload_size']}
                elif action=='mark-tested':
                    if set(body.get('checks',[]))!={'guest-boot','application'}:raise ValueError('Confirm actual boot and application verification')
                    result={'output':self.cli('mark-tested','--state',state_path,'--guest-boot-verified','--application-verified')}
                else:
                    self.stage(record,'Running '+action);result={'output':self.cli(action,'--state',state_path,*self.remote_flags(connection))}
            record.update(status='SUCCEEDED',result=result)
        except Exception as error:
            record.update(status='FAILED',error=str(error)[-3000:])
        finally:
            record['finished_at']=utc_now();self.stage(record,record['status'].title())
            with self.mutex:self.active.discard(key)
