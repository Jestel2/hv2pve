import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controller'))
import hv2pve
from native_receipt import verify_native_receipt
from safety import SafetyError
from state import MigrationState


class NativeReceiptTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.metadata = root / 'delta.json'
        self.receipt = root / 'reference.json'
        self.path = root / 'state.json'
        self.vm = '00000000-0000-0000-0000-000000000001'
        self.meta = {'migration_id':'migration', 'disk_id':'disk0', 'sequence':1,
                     'virtual_size':1024, 'reference_from':'point0', 'reference_to':'point1',
                     'frozen_capture':{'vm_id':self.vm, 'virtual_size':1024,
                         'full_sha256':'b'*64, 'recovery_snapshot_instance_id':'point1', 'target_rct_id':'rct1'}}
        self.metadata.write_text(json.dumps(self.meta))
        self.ref = {'verified':True, 'consistency_level':2, 'vm_id':self.vm,
                    'instance_id':'point1', 'target_rct_id':'rct1', 'full_sha256':'b'*64,
                    'virtual_disk_identifier':'source-disk',
                    'metadata_sha256':hashlib.sha256(self.metadata.read_bytes()).hexdigest()}
        self.receipt.write_text(json.dumps(self.ref))
        self.state = MigrationState('migration')
        self.state.phase = 'TESTED'
        self.state.source = {'vm_id':self.vm}
        self.state.baseline = {'reference_point':{'VirtualDiskIdentifiers':['source-disk']}}
        self.state.sync.update(authoritative_reference_point='point0', pending_reference_point='point1', pending_sequence=1)
        self.state.validation['isolated_boot_verified']=True
        self.state.destination.update(proxmox_vmid=111, tested=True, pristine_snapshot='hv2pve-baseline', pristine_reference_point='point0',
            disk_map={'0':{'disk_id':'disk0','volume':'ceph:vm-111-disk-1','virtual_size':1024}})

    def test_exact_producer_receipt_is_accepted(self):
        proof = verify_native_receipt(self.metadata, self.receipt, self.state, 0)
        self.assertEqual(proof['full_sha256'], 'b'*64)

    def test_wrong_vm_disk_and_modified_metadata_are_rejected(self):
        for field, value in [('vm_id','00000000-0000-0000-0000-000000000002'),
                             ('virtual_disk_identifier','another-disk'), ('metadata_sha256','0'*64)]:
            with self.subTest(field=field):
                self.receipt.write_text(json.dumps({**self.ref,field:value}))
                with self.assertRaises(ValueError):
                    verify_native_receipt(self.metadata,self.receipt,self.state,0)

    def test_native_apply_requires_pristine_snapshot_before_transport(self):
        self.state.destination.pop('pristine_snapshot')
        self.state.save(self.path)
        args=argparse.Namespace(state=self.path,metadata=self.metadata,payload='unused',disk_index=0,reference_receipt=self.receipt)
        with patch.object(hv2pve,'_pve') as transport:
            with self.assertRaisesRegex(SafetyError,'pristine'):
                hv2pve.cmd_apply_proxmox_delta(args)
            transport.assert_not_called()

    def test_full_digest_failure_cannot_publish_a_snapshot_or_commit_proof(self):
        self.state.save(self.path)
        args=argparse.Namespace(state=self.path,metadata=self.metadata,payload='unused',disk_index=0,reference_receipt=self.receipt)
        transport=Mock()
        transport.apply_delta_to_volume.return_value=json.dumps({'destination_verified':True})
        transport.hash_volume.return_value='c'*64
        with patch.object(hv2pve,'_pve',return_value=transport):
            with self.assertRaisesRegex(SafetyError,'full digest'):
                hv2pve.cmd_apply_proxmox_delta(args)
        transport.restore_snapshot.assert_called_once_with(111,'hv2pve-baseline')
        transport.snapshot.assert_not_called()
        self.assertEqual(MigrationState.load(self.path).sync['authoritative_reference_point'],'point0')

    def test_native_commit_requires_destination_proof_even_with_operator_flag(self):
        self.state.sync['mode']='native-rct'
        self.state.save(self.path)
        args=argparse.Namespace(state=self.path,sequence=1,reference_point='point1',verified=True,cutover_ready=False,bundle='unused')
        with self.assertRaisesRegex(SafetyError,'full-digest'):
            hv2pve.cmd_register_sync(args)
        self.assertEqual(MigrationState.load(self.path).sync['authoritative_reference_point'],'point0')
