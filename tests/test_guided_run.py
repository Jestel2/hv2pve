"""Run admission, durable sequencing and human gates with no hypervisor access."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
from console_ops import ConsoleJobs
from workspace import Workspace
from state import MigrationState, atomic_json, utc_now
from guided_run import make_plan, GATE_CHECKS
from guests import PROFILES


class GuidedRunTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.workspace=Workspace(Path(self.temp.name),Path(self.temp.name)/'inventory.json')
        self.jobs=ConsoleJobs(self.workspace);self.addCleanup(lambda:self.jobs.close())
        self.id=str(uuid.uuid4());self.path=self.workspace.states/(self.id+'.json')
        self.state=MigrationState(self.id,phase='SEEDED')
        self.state.source={'vm_id':str(uuid.uuid4()),'vm_name':'LAB','guest_profile':'rocky-linux','disks':[{'VirtualSizeBytes':1024**3}]}
        self.state.destination.update(proxmox_vmid=117,powered_on=True,guest_qualification='unqualified')
        self.state.save(self.path)
        disk=patch('capacity.appliance',return_value={'total_bytes':2**40,'free_bytes':2**40});disk.start();self.addCleanup(disk.stop)
        self.actions=[];self.failure=None
        original=self.jobs.run
        def dispatch(record,body,settings,environment,key,parent=None):
            if parent is None:return original(record,body,settings,environment,key)
            self.assertIn(key,self.jobs.active)
            self.actions.append(body['action']);state=self.workspace.state(self.id)
            if body['action']==self.failure:
                record.update(status='FAILED',error='Injected stage failure',recovery_required=True)
            else:
                action=body['action']
                if action=='baseline':state.phase='BASELINE_READY'
                if action=='seed':state.phase='SEEDED';state.destination['proxmox_vmid']=117
                if action=='test-start':state.destination['powered_on']=True
                if action=='test-stop':state.destination['powered_on']=False
                if action=='mark-tested':
                    self.assertFalse(state.destination['powered_on']);state.destination['tested']=True;state.validation['isolated_boot_verified']=True;state.phase='TESTED'
                if action=='sync':
                    self.assertFalse(state.destination['powered_on']);state.phase='SYNCING';state.sync['sequence']+=1;state.validation['last_sync_verified']=True
                if action=='authorize-cutover':
                    self.assertFalse(state.destination['powered_on']);state.cutover['authorized']=True;state.phase='CUTOVER_IN_PROGRESS'
                if action=='stop-source':state.source['state']='Off'
                if action in {'final-sync','activate-destination'}:self.assertEqual(state.source['state'],'Off')
                if action=='activate-destination':state.destination['powered_on']=True
                if action=='record-cutover':state.phase='CUTOVER_COMPLETE'
                if action=='close-migration':state.phase='CLOSED'
                record.update(status='SUCCEEDED',result={'checks':[{'name':'Identity','passed':True}],'passed':True})
                state.save(self.path)
            record['finished_at']=utc_now();self.jobs.stage(record,record['status'])
        self.addCleanup(patch.stopall)
        patch.object(self.jobs,'run',side_effect=dispatch).start()
        patch.object(self.jobs.pool,'submit',side_effect=lambda callback,*args:callback(*args)).start()

    def start(self,policy='automatic',**extra):
        self.payload={'action':'start-run','migration_id':self.id,'request_id':str(uuid.uuid4()),
                      'confirm':'LAB','cutover_policy':policy,'scope':'isolated-rehearsal','checks':[],**extra}
        accepted=self.jobs.submit(self.payload);self.run_id=accepted['id'];return self.record()

    def record(self):return json.loads((self.jobs.directory/(self.run_id+'.json')).read_text())

    def proceed(self):
        record=self.record();gate=record['guided']['steps'][record['guided']['cursor']]['gate']
        self.continuation={'action':'continue-run','migration_id':self.id,'request_id':str(uuid.uuid4()),
                           'confirm':'LAB','run_id':self.run_id,'gate':gate,'checks':sorted(GATE_CHECKS[gate])}
        self.jobs.submit(self.continuation);return self.record()

    def test_automatic_run_adopts_seed_and_chains_each_mechanical_stage(self):
        record=self.start();self.assertEqual(record['status'],'WAITING')
        self.assertEqual(self.actions,['inspect-workflow','test-start'])
        self.assertNotIn('baseline',self.actions);self.assertNotIn('seed',self.actions)
        record=self.proceed();self.assertEqual(record['status'],'WAITING')
        self.assertEqual(self.actions[-4:],['test-stop','mark-tested','sync','test-start'])
        self.assertNotIn('stop-source',self.actions)
        record=self.proceed();self.assertEqual(record['status'],'WAITING')
        self.assertEqual(self.actions[-5:],['test-stop','authorize-cutover','stop-source','final-sync','activate-destination'])
        self.assertNotIn('record-cutover',self.actions)
        record=self.proceed();self.assertEqual(record['status'],'SUCCEEDED')
        self.assertEqual(self.workspace.state(self.id).phase,'CLOSED')
        identities=[s['job_id'] for s in record['guided']['steps'] if 'job_id' in s]
        self.assertEqual(len(identities),len(set(identities)))
        self.assertEqual(len(self.jobs.list()),1)

    def test_tested_running_destination_is_stopped_before_first_sync(self):
        self.state.phase='TESTED';self.state.destination['tested']=True
        self.state.validation['isolated_boot_verified']=True;self.state.save(self.path)
        record=self.start()
        self.assertEqual(record['status'],'WAITING')
        self.assertEqual(self.actions,['inspect-workflow','test-stop','sync','test-start'])

    def test_pause_policy_never_shuts_down_source_before_downtime_gate(self):
        self.start('pause');self.proceed();record=self.proceed()
        self.assertEqual(record['status'],'WAITING')
        self.assertEqual(record['guided']['steps'][record['guided']['cursor']]['gate'],'downtime')
        self.assertNotIn('authorize-cutover',self.actions);self.assertNotIn('stop-source',self.actions)
        self.proceed();self.assertIn('stop-source',self.actions)

    def test_cancellation_finishes_current_stage_without_dispatching_next(self):
        dispatch=self.jobs.run.side_effect
        def stop_after_test(record,body,settings,environment,key,parent=None):
            result=dispatch(record,body,settings,environment,key,parent=parent)
            if parent and body['action']=='test-start':self.jobs.management.cancel(parent['id'])
            return result
        self.jobs.run.side_effect=stop_after_test
        record=self.start()
        self.assertEqual(record['status'],'CANCELLED')
        self.assertEqual(self.actions,['inspect-workflow','test-start'])
        self.assertNotIn('stop-source',self.actions)
        self.assertTrue(self.workspace.state(self.id).destination['powered_on'])
        self.assertFalse(self.jobs.active)

    def test_start_and_continue_ids_are_idempotent_across_later_gates(self):
        self.start();before=list(self.actions)
        self.assertEqual(self.jobs.submit(self.payload)['id'],self.run_id);self.assertEqual(self.actions,before)
        self.proceed();before=list(self.actions)
        self.jobs.submit(self.continuation);self.assertEqual(self.actions,before)
        with self.assertRaisesRegex(ValueError,'current run checkpoint'):
            self.jobs.submit({**self.continuation,'request_id':str(uuid.uuid4())})

    def test_rejects_unconfirmed_policy_scope_and_source(self):
        for extra in ({'cutover_policy':'silent'},{'scope':'production'},{'confirm':'WRONG'}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):self.start(**extra)
        self.assertEqual(self.actions,[])

    def test_waiting_run_owns_mutations_and_saved_environment(self):
        self.start()
        for action in ('test-stop','sync','start-run'):
            with self.assertRaises(ValueError):
                self.jobs.submit({'action':action,'migration_id':self.id,'request_id':str(uuid.uuid4())})
        with patch.object(self.jobs.connections,'settings',return_value={'changed':True}):
            with self.assertRaisesRegex(ValueError,'original connection'):self.proceed()
        self.assertNotIn('test-stop',self.actions)

    def test_old_checks_cannot_validate_changed_image(self):
        self.start();state=self.workspace.state(self.id);state.sync['sequence']+=1;state.save(self.path)
        with self.assertRaisesRegex(ValueError,'state changed'):self.proceed()
        self.assertNotIn('test-stop',self.actions)

    def test_failed_stage_prevents_all_subsequent_dispatch(self):
        self.start();self.failure='test-stop';record=self.proceed()
        self.assertEqual(record['status'],'FAILED');self.assertTrue(record['recovery_required'])
        self.assertNotIn('mark-tested',self.actions);self.assertNotIn('sync',self.actions)
        with self.assertRaises(ValueError):self.jobs.submit({**self.continuation,'request_id':str(uuid.uuid4())})

    def test_waiting_checkpoint_survives_worker_restart_without_dispatch(self):
        self.start();before=list(self.actions)
        other_dir=Path(self.temp.name)/'copy';other_dir.mkdir()
        import shutil
        shutil.copytree(self.workspace.root,other_dir/'workspace',ignore=shutil.ignore_patterns('copy'))
        workspace=Workspace(other_dir/'workspace',other_dir/'inventory.json')
        other=ConsoleJobs(workspace)
        try:self.assertEqual(other.list()[0]['status'],'WAITING')
        finally:other.close()
        self.assertEqual(self.actions,before)

    def test_restart_marks_running_parent_and_child_interrupted(self):
        self.start();record=self.record();record.update(status='RUNNING');atomic_json(self.jobs.directory/(self.run_id+'.json'),record)
        self.jobs.close();self.jobs.close=lambda:None
        other=ConsoleJobs(self.workspace)
        try:self.assertEqual(other.list()[0]['status'],'INTERRUPTED');self.assertTrue(other.list()[0]['recovery_required'])
        finally:other.close()

    def test_fresh_linux_plan_defaults_to_crash_consistency_and_rejects_application_consistency(self):
        self.state.phase='DISCOVERED';self.state.save(self.path)
        with self.assertRaisesRegex(ValueError,'preparation'):self.start(consistency='CrashConsistent')
        checks=list(PROFILES['rocky-linux'].checks)
        with self.assertRaisesRegex(ValueError,'Linux profiles require crash-consistent'):
            self.start(checks=checks,consistency='ApplicationConsistent')
        record=self.start(checks=checks)
        self.assertEqual(self.actions[:5],['inspect-workflow','preflight','baseline','seed','test-start'])
        baseline=next(step for step in record['guided']['steps'] if step.get('action')=='baseline')
        self.assertEqual(baseline['consistency'],'CrashConsistent')
        self.assertEqual(record['status'],'WAITING')

    def test_unlinked_child_intent_blocks_recovery_dispatch(self):
        self.start();orphan={'id':str(uuid.uuid4()),'guided_parent':self.run_id,'status':'INTERRUPTED','created_at':utc_now()}
        atomic_json(self.jobs.directory/(orphan['id']+'.json'),orphan)
        record=self.proceed();self.assertEqual(record['status'],'FAILED')
        self.assertIn('Unlinked stage intent',record['error']);self.assertNotIn('test-stop',self.actions)

    def test_recovery_consumes_completed_child_without_repeating_it(self):
        self.start();record=self.record();before=list(self.actions)
        # Simulate restart after a successful child receipt but before the
        # parent advanced its cursor. Inspection must allow consuming proof.
        record['guided']['cursor']=0
        record.update(status='INTERRUPTED',recovery_required=True)
        atomic_json(self.jobs.directory/(self.run_id+'.json'),record)
        lifecycle=SimpleNamespace(source=lambda:{},destination=lambda:{},state=lambda:self.workspace.state(self.id))
        self.jobs.inspect_recovery(SimpleNamespace(),{'migration_id':self.id,'recovery_job':self.run_id},lifecycle)
        self.jobs.submit({'action':'resume-job','migration_id':self.id,'recovery_job':self.run_id,
                          'confirm':'LAB','request_id':str(uuid.uuid4())})
        self.assertEqual(self.record()['status'],'WAITING');self.assertEqual(self.actions,before)


class NestedWorkerTests(unittest.TestCase):
    def test_child_completion_retains_parent_lease_and_context(self):
        with tempfile.TemporaryDirectory() as root:
            workspace=Workspace(Path(root),Path(root)/'inventory.json');jobs=ConsoleJobs(workspace)
            try:
                key='migration';jobs.active.add(key)
                parent={'id':str(uuid.uuid4()),'status':'RUNNING','guided':{'cursor':0,'steps':[{}]}}
                child={'id':str(uuid.uuid4()),'action':'discover','guided_parent':parent['id']}
                jobs.current.record=parent
                with patch('console_ops.Connections',return_value=SimpleNamespace(discover=lambda:{'sources':[]})):
                    jobs.run(child,{'action':'discover'},{},{},key,parent=parent)
                self.assertEqual(child['status'],'SUCCEEDED');self.assertIn(key,jobs.active)
                self.assertIs(jobs.current.record,parent)
            finally:jobs.close()

    def test_adopting_running_destination_uses_live_check_without_restarting(self):
        with tempfile.TemporaryDirectory() as root:
            workspace=Workspace(Path(root),Path(root)/'inventory.json');jobs=ConsoleJobs(workspace)
            try:
                identifier=str(uuid.uuid4());state=MigrationState(identifier,phase='SEEDED')
                state.source={'vm_id':str(uuid.uuid4()),'vm_name':'LAB','disk_count':1}
                state.destination.update(proxmox_vmid=117,test_vnet='test',powered_on=True)
                path=workspace.states/(identifier+'.json');state.save(path)
                parent={'id':str(uuid.uuid4()),'status':'RUNNING','guided':{'cursor':0,'steps':[{}]}}
                child={'id':str(uuid.uuid4()),'action':'test-start','migration_id':identifier,'guided_parent':parent['id']}
                jobs.active.add(identifier);jobs.current.record=parent
                def save(callback):
                    current=workspace.state(identifier);callback(current);current.save(path)
                flow=SimpleNamespace(destination=lambda:{},check_pair=Mock(return_value=({}, {'status':'running'})),save=save)
                connection=SimpleNamespace(literal=lambda s:repr(s),powershell=lambda s:'')
                with patch('console_ops.Connections',return_value=connection),patch('console_ops.Lifecycle',return_value=flow),patch.object(jobs,'cli') as cli:
                    jobs.run(child,{'action':'test-start','migration_id':identifier},{},{},identifier,parent=parent)
                self.assertEqual(child['status'],'SUCCEEDED');cli.assert_not_called()
                flow.check_pair.assert_called_once_with(bridge='test');self.assertIn(identifier,jobs.active)
            finally:jobs.close()


if __name__=='__main__':unittest.main()
