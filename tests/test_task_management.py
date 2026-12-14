import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid
from functools import partial
from http.server import ThreadingHTTPServer
import urllib.request
import urllib.error

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
import capacity
from console_ops import ConsoleJobs
from console_auth import ConsoleAuth
from console_server import ConsoleHandler
from state import MigrationState, atomic_json, utc_now
from workspace import Workspace


class TaskManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.workspace=Workspace(self.root,self.root/'inventory.json')
        self.jobs=ConsoleJobs(self.workspace);self.addCleanup(self.jobs.close)
        self.id=str(uuid.uuid4());self.path=self.workspace.states/(self.id+'.json')
        self.state=MigrationState(self.id,phase='DISCOVERED')
        self.state.source={'vm_name':'example-guest','vm_id':str(uuid.uuid4()),'computer_name':'hyperv.example.invalid',
                           'disks':[{'VirtualSizeBytes':capacity.GIB}],'guest_profile':'rocky-linux'}
        self.state.save(self.path)
        self.case=self.root/'artifacts'/self.id;self.case.mkdir(parents=True)
        (self.case/'capture.bin').write_bytes(b'owned-data')

    def job(self,status='SUCCEEDED',**extra):
        record={'id':str(uuid.uuid4()),'migration_id':self.id,'action':'preflight','status':status,'stage':status,
                'created_at':utc_now(),'settings':{},'environment':{},**extra}
        atomic_json(self.jobs.directory/(record['id']+'.json'),record)
        return record

    def cleanup(self):
        plan=self.jobs.management.plan(self.id)
        return self.jobs.management.cleanup(self.id,{'confirm':plan['name'],'token':plan['token']})

    def test_cleanup_preserves_other_migrations_identity_and_audit_and_is_idempotent(self):
        record=self.job();jobdir=self.jobs.directory/record['id'];jobdir.mkdir();(jobdir/'request.json').write_text('{}')
        unrelated=self.root/'artifacts'/str(uuid.uuid4());unrelated.mkdir();(unrelated/'keep').write_text('keep')
        identity=self.root/'ssh'/'identity';identity.write_text('fixture-not-a-key')
        plan=self.jobs.management.plan(self.id)
        self.assertEqual(plan['files'],2)
        result=self.cleanup();self.assertEqual(result['status'],'SUCCEEDED')
        self.assertFalse(self.case.exists());self.assertFalse(jobdir.exists());self.assertFalse(self.path.exists())
        self.assertTrue((unrelated/'keep').exists());self.assertTrue(identity.exists())
        self.assertEqual(self.jobs.list(),[]);self.assertEqual(len(self.jobs.records()),1)
        self.assertTrue((self.jobs.management.archives/'migrations'/self.id/'report.json').exists())
        self.assertEqual(result,self.jobs.management.cleanup(self.id,{'confirm':plan['name'],'token':plan['token']}))

    def test_running_waiting_and_uncertain_work_block_cleanup_without_deletion(self):
        record=self.job()
        for status,extra in [('RUNNING',{}),('WAITING',{}),('INTERRUPTED',{'recovery_required':True})]:
            record.update(status=status,**extra);atomic_json(self.jobs.directory/(record['id']+'.json'),record)
            with self.assertRaises(ValueError):self.jobs.management.plan(self.id)
            self.assertTrue((self.case/'capture.bin').exists())

    def test_cutover_and_pending_sync_cannot_discard_recovery_material(self):
        self.state.destination.update(proxmox_vmid=201,test_vnet='isolated-example',tested=True)
        self.state.validation['isolated_boot_verified']=True;self.state.cutover['authorized']=True
        for phase in ('CUTOVER_IN_PROGRESS','ROLLBACK_IN_PROGRESS'):
            self.state.phase=phase;self.state.save(self.path)
            with self.assertRaises(ValueError):self.jobs.management.plan(self.id)
        self.state.phase='SYNCING';self.state.sync['pending_reference_point']='pending';self.state.save(self.path)
        with self.assertRaisesRegex(ValueError,'pending synchronization'):self.jobs.management.plan(self.id)

    def test_symlink_or_hardlink_fails_entire_plan(self):
        outside=self.root/'outside';outside.write_text('preserve')
        link=self.case/'linked';link.symlink_to(outside)
        with self.assertRaisesRegex(ValueError,'symlink'):self.jobs.management.plan(self.id)
        link.unlink();link.hardlink_to(outside)
        with self.assertRaisesRegex(ValueError,'hard-linked'):self.jobs.management.plan(self.id)
        self.assertEqual(outside.read_text(),'preserve');self.assertTrue(self.path.exists())

    def test_changed_plan_wrong_name_and_traversal_rejected_before_deletion(self):
        plan=self.jobs.management.plan(self.id)
        for payload in ({'confirm':'wrong','token':plan['token']},{'confirm':plan['name'],'token':'old'}):
            with self.assertRaises(ValueError):self.jobs.management.cleanup(self.id,payload)
        (self.case/'another').write_text('changed')
        with self.assertRaisesRegex(ValueError,'changed'):self.jobs.management.cleanup(self.id,{'confirm':plan['name'],'token':plan['token']})
        with self.assertRaises(ValueError):self.jobs.management.plan('../outside')
        self.assertTrue(self.path.exists())

    def test_cleanup_failure_keeps_visible_state_and_retry_finishes_same_intent(self):
        plan=self.jobs.management.plan(self.id);payload={'confirm':plan['name'],'token':plan['token']}
        with patch('task_management.shutil.rmtree',side_effect=OSError('fixture deletion failure')) as remove:
            remove.avoids_symlink_attacks=True
            with self.assertRaises(OSError):self.jobs.management.cleanup(self.id,payload)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.jobs.management.plan(self.id)['status'],'CLEANING')
        with self.assertRaisesRegex(ValueError,'cleaned up'):
            self.jobs.submit({'action':'preflight','migration_id':self.id,'request_id':str(uuid.uuid4())})
        self.assertEqual(self.jobs.management.cleanup(self.id,payload)['status'],'SUCCEEDED')

    def test_allocated_destination_must_be_stopped_before_local_cleanup(self):
        self.state.phase='SEEDED';self.state.destination.update(proxmox_vmid=201,test_vnet='isolated-example');self.state.save(self.path)
        with patch('task_management.Lifecycle.check_pair',side_effect=ValueError('Destination must be stopped')):
            with self.assertRaisesRegex(ValueError,'stopped'):self.jobs.management.plan(self.id)
        self.assertTrue(self.path.exists())

    def test_cancel_waiting_run_releases_owner_but_keeps_journal(self):
        record=self.job('WAITING',guided={'steps':[],'cursor':0})
        result=self.jobs.management.cancel(record['id']);self.assertEqual(result['status'],'CANCELLED')
        with patch.object(self.jobs.pool,'submit') as submit:
            self.jobs.submit({'action':'inspect-workflow','migration_id':self.id,'request_id':str(uuid.uuid4())})
            submit.assert_called_once()
        self.assertTrue(self.path.exists())

    def test_cancel_queued_job_performs_no_remote_operation(self):
        callbacks=[]
        with patch.object(self.jobs.pool,'submit',side_effect=lambda *args:callbacks.append(args)):
            record=self.jobs.submit({'action':'discover','request_id':str(uuid.uuid4())})
        self.jobs.management.cancel(record['id'])
        with patch('console_ops.Connections.discover',side_effect=AssertionError('Cancelled job ran')):
            callback,*args=callbacks[0];callback(*args)
        self.assertEqual(self.jobs.management.read_job(record['id'])['status'],'CANCELLED')
        self.assertFalse(self.jobs.active)

    def test_cancel_running_operation_waits_for_its_receipt(self):
        entered=threading.Event();release=threading.Event()
        def discovery(_):entered.set();release.wait(3);return {'observed_at':utc_now(),'sources':[],'destinations':[],'storages':[]}
        with patch('console_ops.Connections.discover',discovery):
            record=self.jobs.submit({'action':'discover','request_id':str(uuid.uuid4())})
            self.assertTrue(entered.wait(2));result=self.jobs.management.cancel(record['id'])
            self.assertEqual(result['status'],'RUNNING');self.assertIn('environment',self.jobs.active)
            release.set();self.jobs.pool.shutdown(wait=True)
        final=self.jobs.management.read_job(record['id']);self.assertEqual(final['status'],'CANCELLED')
        self.assertIn('result',final);self.assertFalse(self.jobs.active)

    def test_uncertain_child_cannot_be_hidden_by_cancelling_parent(self):
        parent=self.job('FAILED',guided={'steps':[],'cursor':0},recovery_required=True)
        self.job('INTERRUPTED',guided_parent=parent['id'],recovery_required=True)
        with self.assertRaisesRegex(ValueError,'remote work'):self.jobs.management.cancel(parent['id'])
        self.assertEqual(self.jobs.management.read_job(parent['id'])['status'],'FAILED')

    def test_clearing_environment_job_retains_deduplication(self):
        request={'action':'discover','request_id':str(uuid.uuid4())}
        with patch.object(self.jobs.pool,'submit'):
            accepted=self.jobs.submit(request)
        record=self.jobs.management.read_job(accepted['id']);record['status']='SUCCEEDED'
        self.jobs.stage(record,'Succeeded');self.jobs.active.clear()
        self.jobs.management.archive_job(record['id'])
        with patch.object(self.jobs.pool,'submit') as submit:
            self.assertEqual(self.jobs.submit(request)['id'],record['id']);submit.assert_not_called()
        self.assertEqual(self.jobs.list(),[])

    def test_http_cleanup_requires_session_origin_review_and_confirmation(self):
        auth=ConsoleAuth(self.root,True)
        token=auth.login({'username':'fixture','password':'fixture-password-for-tests'},'fixture')
        origins=set()
        handler=partial(ConsoleHandler,directory=str(self.root),receipt=None,workspace=self.workspace,
                        origins=origins,auth=auth,jobs=self.jobs,secure_cookie=False)
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        origin=f'http://127.0.0.1:{server.server_port}';origins.add(origin)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def request(path,body=None,authenticated=True,request_origin=origin):
            headers={'Origin':request_origin,'Content-Type':'application/json'}
            if authenticated:headers['Cookie']='hv2pve_session='+token
            req=urllib.request.Request(origin+path,json.dumps(body).encode() if body is not None else None,headers)
            try:
                with urllib.request.urlopen(req) as response:return response.status,json.load(response)
            except urllib.error.HTTPError as error:
                with error:return error.code,json.load(error)
        try:
            base='/api/migrations/'+self.id
            self.assertEqual(request(base+'/cleanup-plan',authenticated=False)[0],401)
            status,plan=request(base+'/cleanup-plan');self.assertEqual(status,200)
            payload={'confirm':plan['name'],'token':plan['token']}
            self.assertEqual(request(base+'/cleanup',payload,request_origin='https://untrusted.invalid')[0],403)
            self.assertEqual(request(base+'/cleanup',{**payload,'confirm':'wrong'})[0],400)
            self.assertTrue(self.path.exists())
            self.assertEqual(request(base+'/cleanup',payload)[0],200)
            self.assertFalse(self.path.exists())
        finally:server.shutdown();server.server_close();thread.join()


class CapacityTests(unittest.TestCase):
    def test_estimate_scales_with_logical_size_and_existing_usage(self):
        state=SimpleNamespace(source={'disks':[{'VirtualSizeBytes':256*capacity.GIB}]})
        with patch('capacity.appliance',return_value={'total_bytes':1024*capacity.GIB,'free_bytes':700*capacity.GIB}):
            value=capacity.estimate('/fixture',state)
            self.assertFalse(value['passed']);self.assertGreater(value['required_bytes'],768*capacity.GIB)
            self.assertTrue(capacity.estimate('/fixture',state,'sync')['passed'])
            self.assertFalse(capacity.estimate('/fixture',state,'sync',reserved=500*capacity.GIB)['passed'])

    def test_unknown_size_blocks_capture_instead_of_claiming_capacity(self):
        with patch('capacity.appliance',return_value={'total_bytes':1000,'free_bytes':1000}):
            with self.assertRaisesRegex(ValueError,'logical size'):
                capacity.require('/fixture',SimpleNamespace(source={'disks':[{}]}),'baseline')

    def test_unchanged_disk_allows_an_empty_delta_payload(self):
        with patch('capacity.shutil.disk_usage',return_value=SimpleNamespace(free=3*capacity.GIB)):
            capacity.require_transfer('/fixture',0)
            for size in (-1,True,'0'):
                with self.assertRaises(ValueError):capacity.require_transfer('/fixture',size)

    def test_transfer_rechecks_actual_available_bytes(self):
        with patch('capacity.shutil.disk_usage',return_value=SimpleNamespace(free=3*capacity.GIB)):
            with self.assertRaisesRegex(ValueError,'Not enough'):capacity.require_transfer('/fixture',2*capacity.GIB)


if __name__=='__main__':unittest.main()
