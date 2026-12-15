"""Exercise the real phase machine against a stateful fake hypervisor.

No lab host is contacted. Assertions focus on ordering, denied transitions,
identity/scope boundaries and interrupted-job reconciliation, not UI wording.
"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
import hv2pve
from lifecycle import Lifecycle, CUTOVER_CHECKS, VALIDATION_CHECKS, workflow_view
from state import MigrationState, atomic_json
from safety import SafetyError
from console_ops import ConsoleJobs
from workspace import Workspace


class Lab:
    def __init__(self):
        self.source_state='Running';self.destination_state='stopped';self.events=[];self.snapshots={'pristine'}
        self.cfg={'name':'LAB-DEST','sata0':'store:vm-101-disk-0,size=64G','net0':'e1000=00:15:5D:01:02:03,bridge=test','parent':'pristine'}
    def config(self,vmid):return dict(self.cfg)
    def status(self,vmid):return self.destination_state
    def stop(self,vmid):self.events.append('destination-stop');self.destination_state='stopped'
    def start(self,vmid):
        assert self.source_state=='Off';self.events.append('destination-start');self.destination_state='running'
    def set_network(self,vmid,key,value):self.events.append('network');self.cfg[key]=value
    def snapshot(self,vmid,name):
        assert self.destination_state=='stopped';self.events.append('snapshot');self.snapshots.add(name)
    def restore_snapshot(self,vmid,name):
        assert name in self.snapshots;self.cfg['parent']=name;self.events.append('restore')
    @staticmethod
    def with_bridge(value,bridge):return ','.join([v for v in value.split(',') if not v.startswith('bridge=')]+['bridge='+bridge])


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.path=self.root/'state.json';self.lab=Lab();self.id=str(uuid.uuid4())
        s=MigrationState(self.id,phase='SYNCING')
        s.source={'vm_name':'LAB','vm_id':str(uuid.uuid4()),'state':'Running','guest_profile':'linux'}
        s.destination.update(name='LAB-DEST',proxmox_vmid=101,tested=True,powered_on=False,
                             test_vnet='test',production_vnet='cutover',guest_qualification='unqualified',
                             pristine_snapshot='pristine',pristine_reference_point='r1',
                             disk_map={'0':{'slot':'sata0','volume':'store:vm-101-disk-0'}})
        s.validation.update(isolated_boot_verified=True,last_sync_verified=True,baseline_verified=True)
        s.sync.update(sequence=1,authoritative_reference_point='r1');s.save(self.path)
        self.jobs=SimpleNamespace(workspace=SimpleNamespace(root=self.root),stage=lambda *args:None,
                                  cli=self.cli,source_task=self.source_task)
        self.connection=SimpleNamespace(literal=lambda s:"'"+s+"'",settings=lambda:{'source_exports':'C:\\exports'},
                                        environment=lambda:{'proxmox_node':'node'})
        self.record={'id':str(uuid.uuid4())}
        self.flow=Lifecycle(self.jobs,self.connection,self.record,self.path)
        self.flow.pve=lambda:self.lab
        self.flow.source=lambda:{'id':self.flow.state().source['vm_id'],'name':'LAB','state':self.lab.source_state}
        self.flow.destination=lambda:{'vmid':101,'status':self.lab.destination_state,'config':self.lab.config(101),
                                      'bridge':next(x[7:] for x in self.lab.cfg['net0'].split(',') if x.startswith('bridge='))}
        self.flow.isolation=Mock()
        self.flow.has_snapshot=lambda vmid,name:name in self.lab.snapshots

    def source_task(self,connection,record,script,root):
        if 'Stop-VM' in script:
            assert self.lab.destination_state=='stopped';self.lab.events.append('source-stop');self.lab.source_state='Off'
        elif 'Start-VM' in script:
            assert self.lab.destination_state=='stopped' and 'bridge=test' in self.lab.cfg['net0']
            assert any(x.startswith('hv2pve-rollback-') for x in self.lab.snapshots)
            self.lab.events.append('source-start');self.lab.source_state='Running'

    def cli(self,command,*argv):
        args=SimpleNamespace(state=self.path,confirm='LAB',network_verified=True,guest_verified=True,application_verified=True)
        commands={'mark-source-stopped':hv2pve.cmd_mark_source_stopped,'mark-cutover-complete':hv2pve.cmd_mark_cutover_complete,'mark-rolled-back':hv2pve.cmd_mark_rolled_back}
        commands[command](args)
        return ''

    def execute(self,action,**extra):
        # Each explicit operator action has a new durable job identity.
        self.flow.record={'id':str(uuid.uuid4())}
        return self.flow.execute(action,{'confirm':'LAB',**extra})

    def authorize(self):self.execute('authorize-cutover',scope='isolated-rehearsal',checks=list(CUTOVER_CHECKS))

    def final_ready(self):
        self.authorize();self.execute('stop-source')
        s=self.flow.state();s.sync.update(sequence=2,authoritative_reference_point='r2');s.cutover['final_sync_completed_at_utc']='now';s.save(self.path)

    def test_rehearsal_isolation_rejects_physical_uplink_and_routed_bridge(self):
        source = {'forwarding': ['Disabled'], 'networks': [{'type': 'Private'}]}
        for links, addresses, reason in [
            ([{'ifname': 'eno1'}], [], 'unverified uplink'),
            ([], [{'addr_info': [{'scope': 'global'}]}], 'routed addressing'),
        ]:
            self.connection.pve = lambda argv: json.dumps(links if 'link' in argv else addresses)
            with self.assertRaisesRegex(ValueError, reason):
                Lifecycle.isolation(self.flow, source)

    def test_rehearsal_external_switch_must_match_parent_cutover_nic(self):
        self.connection.pve = lambda argv: json.dumps([] if 'link' in argv else [{'addr_info': []}])
        self.connection.settings = lambda: {'source_mode': 'proxmox-agent', 'parent_vmid': 100}
        source = {'forwarding': ['Disabled'], 'networks': [{'type': 'External', 'uplink_macs': ['00-15-5D-01-02-03']}]}
        read_text = Path.read_text
        def read_forwarding(path, *args, **kwargs):
            return '0' if str(path) == '/proc/sys/net/ipv4/ip_forward' else read_text(path, *args, **kwargs)
        with patch('lifecycle.Path.read_text', read_forwarding):
            with self.assertRaisesRegex(ValueError, 'does not map'):
                Lifecycle.isolation(self.flow, source)
            self.lab.cfg['net0'] = 'e1000=00:15:5D:01:02:03,bridge=cutover'
            Lifecycle.isolation(self.flow, source)

    def test_uncertain_restore_cannot_be_proved_by_snapshot_parent(self):
        self.flow.record['effects'] = {'restore': {'status': 'STARTED'}}
        operation = Mock()
        with self.assertRaisesRegex(ValueError, 'Uncertain step'):
            self.flow.effect('restore', operation, lambda: True, reconcile=False)
        operation.assert_not_called()

    def test_missing_retained_snapshot_blocks_source_restart(self):
        self.final_ready()
        self.execute('begin-rollback', checks=['retain-destination-writes'])
        self.lab.snapshots.clear()
        with self.assertRaisesRegex(ValueError, 'snapshot is missing'):
            self.execute('restart-source')
        self.assertEqual(self.lab.source_state, 'Off')

    def test_rollback_rechecks_stopped_destination_on_resume(self):
        self.final_ready()
        self.lab.destination_state = 'running'
        self.flow.record = {'id': str(uuid.uuid4()), 'effects': {'Stop destination': {'status': 'SUCCEEDED'}}}
        with self.assertRaisesRegex(ValueError, 'Destination must be stopped'):
            self.flow.execute('begin-rollback', {'confirm': 'LAB', 'checks': ['retain-destination-writes']})
        self.assertNotIn('snapshot', self.lab.events)

    def test_full_staged_cutover_rollback_and_close_preserves_order_and_scope(self):
        self.final_ready();self.execute('activate-destination')
        self.execute('record-cutover',checks=list(VALIDATION_CHECKS))
        self.assertEqual(self.flow.state().phase,'CUTOVER_COMPLETE')
        self.execute('begin-rollback',checks=['retain-destination-writes'])
        self.assertEqual(self.flow.state().phase,'ROLLBACK_IN_PROGRESS')
        self.assertEqual(self.lab.source_state,'Off')
        self.execute('restart-source');self.execute('record-rollback',checks=list(VALIDATION_CHECKS))
        self.assertEqual(self.flow.state().phase,'ROLLED_BACK')

        summary=self.execute('close-migration')
        self.assertEqual(self.flow.state().phase,'CLOSED')
        self.assertEqual(summary['scope'],'isolated-rehearsal')
        self.assertFalse(summary['production_qualified'])
        self.assertEqual(self.lab.events,['source-stop','network','destination-start','destination-stop','snapshot','network','source-start'])
        self.assertTrue((self.root/'artifacts'/self.id/'completion.json').exists())

    def test_cutover_accepts_already_stopped_source_without_restarting_it(self):
        self.lab.source_state='Off'
        self.authorize();self.execute('stop-source')
        self.assertEqual(self.lab.source_state,'Off')
        self.assertNotIn('source-start',self.lab.events)

    def test_cutover_rejects_transitional_source_power_state(self):
        self.lab.source_state='Stopping'
        with self.assertRaisesRegex(ValueError,'already safely off'):self.authorize()

    def test_production_cannot_use_unqualified_profile_or_rehearsal_authorization(self):
        with self.assertRaises(SafetyError):self.execute('authorize-cutover',scope='production',checks=list(CUTOVER_CHECKS))
        self.final_ready()
        with patch('hv2pve._pve') as remote:
            with self.assertRaisesRegex(SafetyError,'isolated validation'):hv2pve.cmd_activate_production(SimpleNamespace(state=self.path))
            remote.assert_not_called()

    def test_identity_confirmation_and_final_sync_are_required_before_remote_start(self):
        with self.assertRaises(ValueError):self.flow.execute('authorize-cutover',{'confirm':'WRONG'})
        self.authorize()
        with self.assertRaisesRegex(ValueError,'final sync'):self.execute('activate-destination')
        self.assertEqual(self.lab.events,[])

    def test_live_source_restarted_blocks_activation_even_when_metadata_says_off(self):
        self.final_ready();self.lab.source_state='Running'
        with self.assertRaisesRegex(ValueError,'Source must be Off'):self.execute('activate-destination')
        self.assertNotIn('destination-start',self.lab.events)

    def test_rollback_never_restarts_source_before_snapshot_and_isolation(self):
        self.final_ready();self.execute('activate-destination')
        with self.assertRaisesRegex(ValueError,'Retain and isolate'):self.execute('restart-source')
        self.lab.snapshot=Mock(side_effect=RuntimeError('snapshot failed'))
        with self.assertRaisesRegex(RuntimeError,'snapshot failed'):self.execute('begin-rollback',checks=['retain-destination-writes'])
        self.assertEqual(self.lab.source_state,'Off')
        self.assertEqual(self.lab.destination_state,'stopped')

    def test_interrupted_external_effect_uses_postcondition_without_duplicate_start(self):
        operation=Mock();proof=Mock(return_value=True)
        self.flow.record['effects']={'start':{'status':'STARTED'}}
        self.flow.effect('start',operation,proof);operation.assert_not_called()
        self.flow.record['effects']={'start':{'status':'STARTED'}};proof.return_value=False
        with self.assertRaisesRegex(ValueError,'will not be replayed'):self.flow.effect('start',operation,proof)
        operation.assert_not_called()

    def test_windows_validation_must_match_latest_sync(self):
        s=self.flow.state();s.source['guest_profile']='windows-server';s.destination['guest_inspection']={'passed':True,'sequence':0};s.save(self.path)
        with self.assertRaisesRegex(ValueError,'latest sync'):self.authorize()
        self.assertEqual(self.lab.events,[])

    def test_incomplete_or_partial_rollback_does_not_paint_skipped_cutover_green(self):
        s=self.flow.state();s.phase='ROLLED_BACK';s.save(self.path)
        view=workflow_view(s)
        self.assertEqual(next(x['status'] for x in view['steps'] if x['id']=='cutover'),'not-run')
        self.assertFalse(view['production_qualified'])

    def test_source_restart_requires_live_destination_off(self):
        self.final_ready();self.execute('activate-destination');self.execute('begin-rollback',checks=['retain-destination-writes'])
        self.lab.destination_state='running'
        with self.assertRaisesRegex(ValueError,'Destination must be stopped'):self.execute('restart-source')
        self.assertEqual(self.lab.source_state,'Off')


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        disk=patch('capacity.appliance',return_value={'total_bytes':2**40,'free_bytes':2**40});disk.start();self.addCleanup(disk.stop)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.workspace=Workspace(self.root,None);self.jobs=ConsoleJobs(self.workspace);self.addCleanup(self.jobs.close)
        self.id=str(uuid.uuid4());s=MigrationState(self.id);s.source={'vm_name':'LAB','disks':[{'VirtualSizeBytes':1024**3}]};s.save(self.workspace.states/(self.id+'.json'))

    def rejected_fixture(self):
        state=self.workspace.state(self.id);state.phase='DISCOVERED';state.source['vm_id']=str(uuid.uuid4());state.source['disk_count']=1;state.save(self.workspace.states/(self.id+'.json'))
        error="Recovery conversion returned an unusable point (required consistency 'ApplicationConsistent' but provider reported level 2); reference point 'Microsoft:30CCC724-3148-4D69-8DAF-0A5818B744CA' was removed."
        identifier=str(uuid.uuid4())
        record={'id':identifier,'request_id':str(uuid.uuid4()),'digest':'x','migration_id':self.id,'action':'baseline',
                'status':'FAILED','created_at':'now','recovery_required':True,'error':error,
                'request':{'action':'baseline','migration_id':self.id,'consistency':'ApplicationConsistent'},
                'source_task':{'nonce':identifier,'task':'owned-task','receipt':'receipt.json'},
                'settings':self.jobs.connections.settings(),'environment':self.workspace.environment()}
        atomic_json(self.jobs.directory/(identifier+'.json'),record)
        receipt={'nonce':identifier,'status':'FAILED','error':error}
        connection=Mock();connection.settings.return_value=record['settings'];connection.literal=lambda value:"'"+value+"'"
        connection.powershell.return_value=json.dumps({'task_state':'Ready','reference_present':False,'state_present':False,'flat_present':False})
        flow=Lifecycle(self.jobs,connection,{},self.workspace.states/(self.id+'.json'))
        flow.source=lambda:{'name':'LAB','state':'Off'}
        return state,record,receipt,connection,flow

    def test_verified_rejection_can_be_resolved_without_replay_or_erasing_failure(self):
        state,old,receipt,connection,flow=self.rejected_fixture()
        with patch.object(self.jobs,'read_source',return_value=receipt):
            inspected=self.jobs.inspect_recovery(connection,{'migration_id':self.id,'recovery_job':old['id']},flow)
            saved=json.loads((self.jobs.directory/(old['id']+'.json')).read_text())
            self.assertEqual(inspected['resolution']['kind'],'baseline-consistency-rejected')
            self.assertFalse(self.jobs.public_job(saved)['resumable'])
            self.assertEqual(flow.state().source['state'],'Off')
            self.jobs.resolve_baseline_failure(connection,{'migration_id':self.id,'recovery_job':old['id']},flow,{'id':'resolution'})
        saved=json.loads((self.jobs.directory/(old['id']+'.json')).read_text())
        self.assertEqual(saved['status'],'FAILED');self.assertEqual(saved['error'],old['error'])
        self.assertEqual(saved['source_task'],old['source_task']);self.assertFalse(saved['recovery_required'])
        self.assertFalse(flow.state().validation['baseline_verified'])
        with patch.object(self.jobs.pool,'submit'):
            new=self.jobs.submit({'action':'baseline','migration_id':self.id,'consistency':'CrashConsistent','request_id':str(uuid.uuid4())})
            self.assertNotEqual(new['id'],old['id'])

    def test_failed_capture_resolution_rejects_uncertain_or_accepted_work(self):
        state,old,receipt,connection,_=self.rejected_fixture()
        for change in [{'nonce':'wrong'},{'status':'SUCCEEDED'},{'error':receipt['error'].replace('was removed.','cleanup failed.')}]:
            self.assertIsNone(self.jobs.rejected_baseline_proof(connection,old,state,{**receipt,**change}))
        for proof in [{'task_state':'Running'}, {'reference_present':True}, {'state_present':True}, {'flat_present':True}]:
            connection.powershell.return_value=json.dumps({'task_state':'Ready','reference_present':False,'state_present':False,'flat_present':False,**proof})
            with self.assertRaisesRegex(ValueError,'manual recovery'):
                self.jobs.rejected_baseline_proof(connection,old,state,receipt)
        state.destination['proxmox_vmid']=116
        self.assertIsNone(self.jobs.rejected_baseline_proof(connection,old,state,receipt))
        state.destination['proxmox_vmid']=None;old['cli_steps']={'seed':{'status':'STARTED'}}
        self.assertIsNone(self.jobs.rejected_baseline_proof(connection,old,state,receipt))

    def test_source_terminal_failure_cannot_be_resumed_and_resolution_requires_name(self):
        _,old,_,_,_=self.rejected_fixture();old['source_terminal_failure']=True
        atomic_json(self.jobs.directory/(old['id']+'.json'),old)
        request={'migration_id':self.id,'recovery_job':old['id'],'confirm':'LAB','request_id':str(uuid.uuid4())}
        with self.assertRaisesRegex(ValueError,'cannot be resumed'):
            self.jobs.submit({**request,'action':'resume-job'})
        with self.assertRaisesRegex(ValueError,'exact source'):
            self.jobs.submit({**request,'action':'resolve-baseline-failure','confirm':'WRONG'})

    def test_each_baseline_attempt_has_distinct_preserved_root_and_legacy_resume_keeps_root(self):
        settings={'source_exports':'M:\\exports'}
        first={'id':str(uuid.uuid4())};second={'id':str(uuid.uuid4())}
        root=self.jobs.baseline_export_root(first,settings)
        self.assertNotEqual(root,self.jobs.baseline_export_root(second,settings))
        self.assertEqual(root,self.jobs.baseline_export_root(first,settings))
        legacy={'id':str(uuid.uuid4()),'source_task':{'task':'retained'}}
        self.assertEqual(self.jobs.baseline_export_root(legacy,settings),settings['source_exports'])

    def test_guest_profile_can_be_selected_only_before_destination_creation(self):
        state,_,_,connection,_=self.rejected_fixture()
        for phase,vmid,expected in [('BASELINE_READY',None,'SUCCEEDED'),('SEEDED',116,'FAILED')]:
            state.phase=phase;state.destination['proxmox_vmid']=vmid;state.save(self.workspace.states/(self.id+'.json'))
            record={'id':str(uuid.uuid4()),'action':'select-guest-profile','migration_id':self.id}
            with patch('console_ops.Connections',return_value=connection):
                self.jobs.run(record,{'action':'select-guest-profile','migration_id':self.id,'guest_profile':'rocky-linux'},self.jobs.connections.settings(),self.workspace.environment(),self.id)
            self.assertEqual(record['status'],expected)
            if expected=='SUCCEEDED':self.assertEqual(self.workspace.state(self.id).source['guest_profile'],'rocky-linux')

    def test_idempotency_is_not_limited_to_the_last_hundred_jobs(self):
        request_id=str(uuid.uuid4());body={'action':'preflight','migration_id':self.id}
        import hashlib
        digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
        for i in range(105):
            atomic_json(self.jobs.directory/(str(i)+'.json'),{'id':str(i),'request_id':request_id if i==0 else str(uuid.uuid4()),
                'digest':digest,'migration_id':self.id,'action':'preflight','created_at':str(i).zfill(5),'status':'SUCCEEDED'})
        self.assertEqual(self.jobs.submit({**body,'request_id':request_id})['id'],'0')

    def test_unresolved_mutating_job_blocks_new_write_but_allows_inspection(self):
        atomic_json(self.jobs.directory/'old.json',{'id':'old','request_id':str(uuid.uuid4()),'digest':'x','migration_id':self.id,
            'action':'sync','created_at':'now','status':'INTERRUPTED','recovery_required':True})
        with self.assertRaisesRegex(ValueError,'retained interrupted job'):
            self.jobs.submit({'action':'sync','migration_id':self.id,'request_id':str(uuid.uuid4())})
        with patch.object(self.jobs.pool,'submit'):
            record=self.jobs.submit({'action':'inspect-workflow','migration_id':self.id,'request_id':str(uuid.uuid4())})
            self.assertEqual(record['status'],'QUEUED')

    def test_recovery_requires_fresh_inspection_and_original_environment(self):
        record={'id':str(uuid.uuid4()),'request_id':str(uuid.uuid4()),'digest':'x','migration_id':self.id,'action':'sync',
                'created_at':'now','status':'INTERRUPTED','request':{'action':'sync','migration_id':self.id},
                'settings':self.jobs.connections.settings(),'environment':self.workspace.environment()}
        path=self.jobs.directory/(record['id']+'.json');atomic_json(path,record)
        request={'action':'resume-job','migration_id':self.id,'recovery_job':record['id'],'confirm':'LAB','request_id':str(uuid.uuid4())}
        with self.assertRaisesRegex(ValueError,'Inspect this interrupted job'):self.jobs.submit(request)
        from state import utc_now
        record['recovery_inspected_at']=utc_now();record['environment']['name']='different';atomic_json(path,record)
        with self.assertRaisesRegex(ValueError,'original connection'):self.jobs.submit(request)

    def test_transfer_reuses_only_verified_artifacts_and_preserves_mismatch(self):
        import hashlib
        target=self.root/'delta.bin';target.write_bytes(b'verified')
        metadata={'sha256':hashlib.sha256(b'verified').hexdigest(),'length':8}
        self.jobs.transfer(None,'remote',target,metadata,'alias')
        with self.assertRaisesRegex(ValueError,'Retained artifact hash differs'):
            self.jobs.transfer(None,'remote',target,{**metadata,'sha256':'0'*64},'alias')
        self.assertEqual(target.read_bytes(),b'verified')

class ValidationPreconditionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.workspace=Workspace(Path(self.temp.name),None)
        self.jobs=ConsoleJobs(self.workspace);self.addCleanup(self.jobs.close)
        self.state=MigrationState(str(uuid.uuid4()),phase='SEEDED')
        self.state.source={'vm_name':'LAB','vm_id':str(uuid.uuid4()),'disk_count':1}
        self.state.destination.update(proxmox_vmid=117,powered_on=True,test_vnet='test')
        self.path=self.workspace.states/(self.state.migration_id+'.json');self.state.save(self.path)
        self.record={'id':str(uuid.uuid4()),'migration_id':self.state.migration_id,'action':'mark-tested',
                     'status':'RUNNING','recovery_required':True,'created_at':'now','request':{'action':'mark-tested'}}

    def failed_cli(self):
        before=self.path.read_bytes();self.jobs.current.record=self.record
        with self.assertRaisesRegex(RuntimeError,'Retained CLI failed'):
            self.jobs.cli('mark-tested','--state',self.path,'--guest-boot-verified','--application-verified')
        self.assertEqual(self.path.read_bytes(),before)
        self.record.update(status='FAILED',error='retained validation failure')
        atomic_json(self.jobs.directory/(self.record['id']+'.json'),self.record)
        self.jobs.current.record=None

    def test_real_cli_rejection_is_a_noop_and_inspection_unblocks_stop_without_replay(self):
        self.failed_cli()
        self.assertFalse(self.jobs.list()[0]['resumable'])
        flow=Lifecycle(self.jobs,Mock(),{},self.path)
        flow.source=lambda:{'state':'Off','name':'LAB'}
        flow.destination=lambda:{'status':'running','vmid':117}
        with patch.object(self.jobs,'cli',side_effect=AssertionError('must not replay')):
            result=self.jobs.inspect_recovery(Mock(),{'migration_id':self.state.migration_id,'recovery_job':self.record['id']},flow)
        saved=json.loads((self.jobs.directory/(self.record['id']+'.json')).read_text())
        self.assertFalse(saved['recovery_required']);self.assertEqual(saved['status'],'FAILED')
        self.assertEqual(result['resolution']['kind'],'validation-precondition')
        state=MigrationState.load(self.path)
        self.assertEqual(state.phase,'SEEDED');self.assertTrue(state.destination['powered_on'])
        self.assertFalse(state.validation['isolated_boot_verified'])
        with patch.object(self.jobs.pool,'submit'):
            accepted=self.jobs.submit({'action':'test-stop','migration_id':state.migration_id,'request_id':str(uuid.uuid4())})
            self.assertEqual(accepted['status'],'QUEUED')

    def test_missing_uncertain_other_failure_or_wrong_request_never_clears_recovery(self):
        self.failed_cli();identity=next(iter(self.record['cli_steps']))
        root=self.jobs.directory/self.record['id'];path=root/(identity+'.result.json');good=json.loads(path.read_text())
        for change in [{'returncode':None},{'uncertain':True},{'stderr':'ERROR: disk write failed'},{'stdout':'unrecognized output'}]:
            atomic_json(path,{**good,**change});self.assertIsNone(self.jobs.validation_rejection(self.record))
        atomic_json(path,good)
        self.assertIsNone(self.jobs.validation_rejection({**self.record,'action':'apply-proxmox-delta'}))
        self.assertIsNone(self.jobs.validation_rejection({**self.record,'effects':{'write':{'status':'STARTED'}}}))
        request_path=root/(identity+'.request.json');request=json.loads(request_path.read_text());request['argv'][2]='test-stop'
        atomic_json(request_path,request);self.assertIsNone(self.jobs.validation_rejection(self.record))
        path.unlink();self.assertIsNone(self.jobs.validation_rejection(self.record))

    def test_recorded_or_live_running_destination_rejects_before_cli_without_recovery_trap(self):
        for recorded in (True,False):
            self.state.destination['powered_on']=recorded;self.state.save(self.path)
            record={**self.record,'id':str(uuid.uuid4())}
            connection=Mock();connection.literal=lambda value:"'"+value+"'"
            body={'action':'mark-tested','migration_id':self.state.migration_id,'checks':['guest-boot','application']}
            with patch('console_ops.Connections',return_value=connection), patch('console_ops.Lifecycle.check_pair',side_effect=ValueError('Destination must be stopped')), patch.object(self.jobs,'cli') as cli:
                self.jobs.run(record,body,self.jobs.connections.settings(),self.workspace.environment(),self.state.migration_id)
                cli.assert_not_called()
            self.assertEqual(record['status'],'FAILED');self.assertFalse(record['recovery_required'])
            self.assertFalse(MigrationState.load(self.path).validation['isolated_boot_verified'])

class GuestAndReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.workspace=Workspace(self.root,None);self.path=self.workspace.states/(str(uuid.uuid4())+'.json')
        s=MigrationState(self.path.stem,phase='SEEDED');s.source={'vm_name':'WIN','vm_id':str(uuid.uuid4()),'guest_profile':'windows-server'}
        s.destination.update(proxmox_vmid=10,test_vnet='test',production_vnet='cutover',powered_on=True,windows_identity='original',guest_qualification='unqualified')
        s.save(self.path)
        self.jobs=SimpleNamespace(workspace=self.workspace,stage=lambda *a:None)
        self.connection=Mock();self.flow=Lifecycle(self.jobs,self.connection,{'id':str(uuid.uuid4())},self.path)
        self.flow.destination=lambda:{'vmid':10,'status':'running','bridge':'test','config':{}}

    def proof(self,**changes):
        proof={'setup':0,'oobe':0,'audit':0,'machine_guid':'original','device_errors':[],
               'drivers':[],'desktop_session_present':False};proof.update(changes)
        self.connection.guest_powershell.return_value=json.dumps(proof)
        return self.flow.inspect_guest()

    def test_audit_mode_identity_change_and_device_errors_never_pass(self):
        for changes in [{'audit':1},{'oobe':1},{'setup':1},{'machine_guid':'different'},
                        {'device_errors':[{'Name':'NIC','ConfigManagerErrorCode':28}]}]:
            with self.subTest(changes=changes):self.assertFalse(self.proof(**changes)['passed'])
        self.assertTrue(self.proof()['passed'])
        self.assertFalse(self.flow.state().destination['guest_inspection']['desktop_session_present'])

    def test_report_contains_scope_and_disk_proof_without_private_connection_settings(self):
        s=self.flow.state();s.sync['disks']={'0':{'sequence':2,'full_sha256':'a'*64,'reference_point':'r2','private_path':'not-exported'}}
        s.source['console_environment']={'private_setting':'not-exported'};s.save(self.path)
        report=self.workspace.report(self.path.stem)
        self.assertEqual(report['disk_verification']['0']['full_sha256'],'a'*64)
        self.assertNotIn('not-exported',json.dumps(report))
        self.assertFalse(report['migration']['workflow']['production_qualified'])

    def test_guest_agent_stale_pid_output_is_drained_without_resubmission(self):
        from connections import Connections
        c=Connections(self.root,lambda:{})
        nonce='HV2PVE-test-nonce'
        c.pve=Mock(side_effect=[json.dumps({'pid':42}),json.dumps({'exited':1,'exitcode':0,'out-data':'old retained output'}),json.dumps({'exited':1,'exitcode':0,'out-data':nonce+'\r\nverified'})])
        with patch('uuid.uuid4',return_value='test-nonce'),patch('connections.time.sleep'):
            self.assertEqual(c.guest_powershell(10,'Get-Date'),'verified')
        self.assertEqual(sum(a.args[0][2]=='exec' for a in c.pve.call_args_list),1)

    def test_cli_receipt_is_consumed_without_reexecuting_the_command(self):
        import hashlib
        import threading
        jobs=ConsoleJobs(self.workspace);self.addCleanup(jobs.close)
        record={'id':str(uuid.uuid4()),'status':'RUNNING','created_at':'now','cli_steps':{}}
        args=['status','--state',str(self.path)]
        controller=Path(__file__).resolve().parents[1]/'controller/hv2pve.py'
        argv=['python3',str(controller),*args]
        identity=hashlib.sha256(json.dumps(argv).encode()).hexdigest()[:24]
        record['cli_steps'][identity]={'status':'STARTED','label':'status'}
        directory=jobs.directory/record['id'];directory.mkdir()
        atomic_json(directory/(identity+'.result.json'),{'returncode':0,'stdout':'retained proof','stderr':''})
        jobs.current.record=record
        with patch('console_ops.subprocess.Popen') as spawn:
            self.assertEqual(jobs.cli(*args),'retained proof');spawn.assert_not_called()
        atomic_json(directory/(identity+'.result.json'),{'returncode':1,'stdout':'','stderr':'write uncertain'})
        with patch('console_ops.subprocess.Popen') as spawn:
            with self.assertRaisesRegex(RuntimeError,'will not be replayed'):jobs.cli(*args)
            spawn.assert_not_called()
