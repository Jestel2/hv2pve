import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
from jobs import Jobs, JobConflict
from state import MigrationState


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        state=MigrationState('owned');state.save(self.root/'owned.json')
        self.completed=threading.Event()
        self.release=threading.Event()
        def execute(argv):
            self.completed.set();self.release.wait(5)
            return subprocess.CompletedProcess(argv,0,'actual command output','')
        self.jobs=Jobs(self.root,self.root/'controller.py','pve',execute=execute)
        self.addCleanup(self.jobs.close);self.addCleanup(self.release.set)

    def test_unauthorized_operator_and_arbitrary_commands_rejected_before_job(self):
        with self.assertRaises(PermissionError):self.jobs.submit(42,{'migration_id':'owned','action':'status'})
        for payload in [{'migration_id':'../other','action':'status'}, {'migration_id':'owned','action':'shell'},
                        {'migration_id':'owned','action':'status','command':'anything'},
                        {'migration_id':'owned','action':'activate-production'}]:
            with self.assertRaises(ValueError):self.jobs.submit(0,payload)
        self.assertFalse(list(self.jobs.directory.glob('*.json')))

    def test_duplicate_job_rejected_and_only_real_exit_code_completes_job(self):
        job=self.jobs.submit(0,{'migration_id':'owned','action':'status'})
        self.assertEqual(job['status'],'QUEUED')
        self.assertTrue(self.completed.wait(2))
        with self.assertRaises(JobConflict):self.jobs.submit(0,{'migration_id':'owned','action':'status'})
        self.assertEqual(self.jobs.get(0,job['id'])['status'],'RUNNING')
        self.release.set();self.jobs.close()
        result=self.jobs.get(0,job['id'])
        self.assertEqual(result['status'],'SUCCEEDED');self.assertEqual(result['output'],'actual command output')
        self.assertEqual(result['owner_uid'],0)

    def test_nonzero_command_never_reports_success(self):
        self.jobs.execute=lambda argv:subprocess.CompletedProcess(argv,2,'','command failed')
        job=self.jobs.submit(0,{'migration_id':'owned','action':'status'});self.jobs.close()
        result=self.jobs.get(0,job['id']);self.assertEqual(result['status'],'FAILED');self.assertEqual(result['returncode'],2)

    def test_restart_marks_unfinished_job_interrupted_without_replay(self):
        path=self.jobs.directory/'old.json'
        path.write_text(json.dumps({'id':'old','owner_uid':0,'status':'RUNNING'}))
        invoked=[]
        self.jobs.close()
        recovered=Jobs(self.root,self.root/'controller.py','pve',execute=lambda argv:invoked.append(argv))
        recovered.close()
        self.assertEqual(json.loads(path.read_text())['status'],'INTERRUPTED');self.assertEqual(invoked,[])

    def test_second_worker_cannot_interrupt_the_active_workers_jobs(self):
        with self.assertRaises(JobConflict):Jobs(self.root,self.root/'controller.py','pve')

    def test_symlinked_state_and_incomplete_native_inputs_rejected(self):
        (self.root/'alias.json').symlink_to(self.root/'owned.json')
        with self.assertRaises(ValueError):self.jobs.submit(0,{'migration_id':'alias','action':'status'})
        with self.assertRaises(ValueError):self.jobs.submit(0,{'migration_id':'owned','action':'apply-native','sequence':1})

    def test_uncertain_submission_with_same_request_id_does_not_execute_twice(self):
        request={'migration_id':'owned','action':'status','request_id':str(uuid.uuid4())}
        first=self.jobs.submit(0,request)
        self.assertTrue(self.completed.wait(2))
        second=self.jobs.submit(0,request)
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(len(list(self.jobs.directory.glob('*.json'))),1)
        with self.assertRaises(JobConflict):self.jobs.submit(0,{**request,'action':'test-start'})
