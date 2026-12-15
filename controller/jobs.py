"""Owned asynchronous operations over the real controller CLI.

This module grants no network authority. Its caller must authenticate the
operator; the Unix API uses kernel peer credentials. Inputs select an owned
migration and a fixed operation, never a command, credential or filesystem path.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import uuid

from state import MigrationState, atomic_json


class JobConflict(ValueError):
    pass


class Jobs:
    actions = {'status','test-start','test-stop','ingest-sync','apply-native','commit-sync','seed'}

    def __init__(self, root, cli, pve_host, *, local=False, layout='flat', operators=(0,), environment=None, execute=None):
        self.root=Path(root).resolve()
        self.cli=Path(cli).resolve()
        self.pve_host=pve_host
        self.local=local
        self.layout=layout
        self.operators=set(operators)
        self.environment=environment or {}
        self.execute=execute or self._execute
        self.directory=self.root/'.jobs'
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.worker_lease=os.open(self.directory/'.worker.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:fcntl.flock(self.worker_lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.worker_lease)
            raise JobConflict('Another worker owns this job store')
        self.pool=ThreadPoolExecutor(max_workers=2)
        self.mutex=threading.RLock()
        # A process restart cannot establish whether a remote operation ended.
        # Preserve the record and require inspection instead of auto-replaying.
        for path in self.directory.glob('*.json'):
            data=json.loads(path.read_text())
            if data['status'] in {'QUEUED','RUNNING'}:
                data.update(status='INTERRUPTED',error='Worker restarted; inspect remote state before retry',finished_at=self.now())
                atomic_json(path,data)

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def authenticated(self, uid):
        if uid not in self.operators:
            raise PermissionError('Operator identity is not authorized')

    def state_path(self, migration):
        if not isinstance(migration,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',migration):
            raise ValueError('Invalid migration ID')
        path=self.root/migration/'controller-state.json' if self.layout=='case' else self.root/(migration+'.json')
        if path.is_symlink() or not path.resolve().is_relative_to(self.root):
            raise ValueError('State path is not owned by this worker')
        state=MigrationState.load(path)
        if state.migration_id != migration:
            raise ValueError('Migration identity does not match its owned state')
        return path,state

    def argv(self, payload):
        if not isinstance(payload,dict) or set(payload)-{'migration_id','action','sequence'}:
            raise ValueError('Only migration ID, action and sequence are accepted')
        action=payload.get('action')
        if action not in self.actions:
            raise ValueError('Unsupported operation; production operations are not exposed')
        if action not in {'ingest-sync','apply-native'} and 'sequence' in payload:
            raise ValueError('Sequence is not used by this operation')
        path,state=self.state_path(payload.get('migration_id'))
        argv=['python3',str(self.cli)]
        remote=['--pve-host',self.pve_host]+(['--pve-local'] if self.local else [])
        if action in {'test-start','test-stop'}:
            if payload.get('sequence') is not None:raise ValueError('Sequence is not used by this operation')
            argv += [action,'--state',str(path),*remote]
        elif action=='status':
            argv += ['status','--state',str(path)]
        elif action in {'ingest-sync','apply-native'}:
            sequence=payload.get('sequence')
            if type(sequence) is not int or sequence<=0:raise ValueError('A positive sequence is required')
            directory=path.parent/('cycle'+str(sequence))
            if directory.is_symlink() or not directory.resolve().is_relative_to(path.parent.resolve()):
                raise ValueError('Input directory is not owned')
            for filename in ('delta.json','delta.bin','reference.json'):
                artifact=directory/filename
                if artifact.is_symlink() or not artifact.is_file():raise ValueError('Complete operator-collected inputs are required')
            if action=='ingest-sync':argv += ['ingest-sync','--state',str(path),'--input',str(directory/'delta.json')]
            else:argv += ['apply-proxmox-delta','--state',str(path),'--disk-index','0','--metadata',str(directory/'delta.json'),
                          '--payload',str(directory/'delta.bin'),'--reference-receipt',str(directory/'reference.json'),*remote]
        elif action=='commit-sync':
            sequence=state.sync.get('pending_sequence')
            reference=state.sync.get('pending_reference_point')
            if not sequence or not reference:raise ValueError('No verified sync is pending')
            # The controller checks actual per-disk full-digest proof. A caller
            # cannot supply a verification flag or a replacement reference.
            argv += ['register-sync','--state',str(path),'--sequence',str(sequence),'--reference-point',reference,'--verified']
        else:
            required={'storage','test_vnet','production_vnet'}
            if not all(self.environment.get(k) for k in required):raise ValueError('Worker environment is not configured')
            preparation=path.parent/'guest-preparation.json'
            if preparation.is_symlink() or not preparation.is_file():raise ValueError('Verified operator preparation is required before seed')
            proof=json.loads(preparation.read_text())
            if proof.get('vm_id')!=state.source.get('vm_id') or proof.get('verified') is not True:
                raise ValueError('Preparation belongs to another source or is unverified')
            argv += ['seed','--state',str(path),'--storage',self.environment['storage'],'--test-vnet',self.environment['test_vnet'],
                     '--production-vnet',self.environment['production_vnet'],'--export-root',str(path.parent/'seed'),
                     '--staging-root',str(path.parent/'staging'),'--guest-profile',proof['profile'],'--keep-failed-vm',*remote]
            for check in proof['checks']:argv += ['--confirm-guest-check',check]
        return argv

    def submit(self, uid, payload):
        self.authenticated(uid)
        if not isinstance(payload,dict):raise ValueError('A JSON object is required')
        body=dict(payload)
        request_id=body.pop('request_id',None)
        if request_id is not None:request_id=str(uuid.UUID(request_id))
        digest=hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with self.mutex:
            key=None
            if request_id:
                key=self.directory/'.requests'/(str(uid)+'-'+request_id+'.json')
                if key.is_symlink():raise ValueError('Invalid request record')
                if key.exists():
                    prior=json.loads(key.read_text())
                    if prior['digest']!=digest:raise JobConflict('Request ID was used for a different operation')
                    return self.get(uid,prior['job_id'])
            argv=self.argv(body)
            migration=body['migration_id']
            lease=os.open(self.directory/(migration+'.lease'),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(lease)
                raise JobConflict('Another job owns this migration')
            job={'id':str(uuid.uuid4()),'owner_uid':uid,'migration_id':migration,'action':body['action'],'request_id':request_id,
                 'status':'QUEUED','created_at':self.now(),'started_at':None,'finished_at':None}
            try:
                atomic_json(self.directory/(job['id']+'.json'),job)
                if key:atomic_json(key,{'job_id':job['id'],'digest':digest})
                # The worker owns subsequent mutations. Return the persisted
                # submission snapshot so a fast thread cannot report RUNNING
                # before that transition has reached the durable job record.
                submitted=dict(job)
                self.pool.submit(self.run,job,argv,lease)
            except Exception as error:
                job.update(status='FAILED',error=str(error)[:4096],finished_at=self.now())
                atomic_json(self.directory/(job['id']+'.json'),job)
                os.close(lease)
                raise
            return submitted

    def run(self, job, argv, lease):
        path=self.directory/(job['id']+'.json')
        try:
            job.update(status='RUNNING',started_at=self.now());atomic_json(path,job)
            result=self.execute(argv)
            job.update(returncode=result.returncode,output=result.stdout[-8192:],error=result.stderr[-4096:],
                       status='SUCCEEDED' if result.returncode==0 else 'FAILED')
        except Exception as error:
            job.update(status='FAILED',error=str(error)[:4096])
        finally:
            job['finished_at']=self.now()
            try:atomic_json(path,job)
            finally:os.close(lease)

    @staticmethod
    def _execute(argv):
        return subprocess.run(argv,capture_output=True,text=True,timeout=86400,check=False)

    def get(self, uid, job_id):
        self.authenticated(uid)
        canonical=str(uuid.UUID(job_id))
        path=self.directory/(canonical+'.json')
        if path.is_symlink():raise ValueError('Invalid job record')
        data=json.loads(path.read_text())
        if data['owner_uid']!=uid:raise PermissionError('Job belongs to another operator')
        return data

    def close(self):
        self.pool.shutdown(wait=True)
        if self.worker_lease is not None:
            os.close(self.worker_lease)
            self.worker_lease=None
