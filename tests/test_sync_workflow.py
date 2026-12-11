from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
import hv2pve
from safety import SafetyError
from state import MigrationState


class SyncWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "state.json"
        state = MigrationState("m1", phase="TESTED")
        state.source = {"vm_name": "LAB01", "state": "Running"}
        state.destination.update(proxmox_vmid=101, tested=True, test_vnet="isolated",
                                 production_vnet="production",
                                 disk_map={"0": {"volume": "ceph:vm-101-disk-0", "virtual_size": 32}})
        state.validation["isolated_boot_verified"] = True
        state.sync["authoritative_reference_point"] = "r0"
        state.save(self.path)
        self.input = self.root / "sync.json"

    def args(self, **values):
        return SimpleNamespace(state=self.path, input=self.input, sequence=values.pop("sequence", 1),
                               reference_point=values.pop("reference_point", "r1"),
                               verified=values.pop("verified", True), bundle=None,
                               cutover_ready=values.pop("cutover_ready", False), confirm="LAB01", **values)

    def ingest(self, sequence=1, base="r0", new="r1", **changes):
        meta = dict(migration_id="m1", sequence=sequence,
                    base_reference_point_instance_id=base, new_reference_point_instance_id=new)
        meta.update(changes)
        self.input.write_text(json.dumps(meta))
        return hv2pve.cmd_ingest_sync(self.args())

    def commit_first(self):
        self.ingest()
        hv2pve.cmd_register_sync(self.args(cutover_ready=True))

    def stop_source(self):
        self.commit_first()
        hv2pve.cmd_authorize_cutover(self.args())
        hv2pve.cmd_mark_source_stopped(self.args())

    def test_wrong_migration_chain_and_sequence_leave_state_unchanged(self):
        original = self.path.read_bytes()
        for changes in ({"migration_id": "other"}, {"sequence": 3},
                        {"base_reference_point_instance_id": "other"},
                        {"new_reference_point_instance_id": "r0"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.ingest(**changes)
                self.assertEqual(self.path.read_bytes(), original)

    def test_pending_sync_cannot_be_overwritten(self):
        self.ingest()
        before = self.path.read_bytes()
        with self.assertRaises(SafetyError):
            self.ingest(new="different")
        self.assertEqual(self.path.read_bytes(), before)

    def test_register_requires_ingested_metadata(self):
        with self.assertRaises(ValueError):
            hv2pve.cmd_register_sync(self.args())

    def test_register_must_match_pending_sequence(self):
        self.ingest()
        with self.assertRaises(ValueError):
            hv2pve.cmd_register_sync(self.args(sequence=2))

    def test_unverified_sync_does_not_advance_reference(self):
        self.ingest()
        with self.assertRaises(SafetyError):
            hv2pve.cmd_register_sync(self.args(verified=False))
        state = MigrationState.load(self.path)
        self.assertEqual(state.sync["authoritative_reference_point"], "r0")
        self.assertEqual(state.sync["pending_reference_point"], "r1")

    def test_final_sync_preserves_cutover_phase(self):
        self.stop_source()
        self.ingest(sequence=2, base="r1", new="r2")
        hv2pve.cmd_register_sync(self.args(sequence=2, reference_point="r2"))
        self.assertEqual(MigrationState.load(self.path).phase, "CUTOVER_IN_PROGRESS")
        hv2pve.cmd_mark_final_sync(self.args())
        self.assertIsNotNone(MigrationState.load(self.path).cutover["final_sync_completed_at_utc"])

    def test_pre_shutdown_sync_cannot_be_marked_final(self):
        self.stop_source()
        with self.assertRaises(SafetyError):
            hv2pve.cmd_mark_final_sync(self.args())

    def test_new_pending_sync_invalidates_final_sync(self):
        self.test_final_sync_preserves_cutover_phase()
        self.ingest(sequence=3, base="r2", new="r3")
        self.assertIsNone(MigrationState.load(self.path).cutover["final_sync_completed_at_utc"])
        with patch("hv2pve._pve") as pve:
            with self.assertRaises(SafetyError):
                hv2pve.cmd_activate_production(self.args())
            pve.assert_not_called()

    def test_final_sync_requires_source_stop(self):
        self.commit_first()
        hv2pve.cmd_authorize_cutover(self.args())
        with self.assertRaises(SafetyError):
            self.ingest(sequence=2, base="r1", new="r2")

    def test_wrong_disk_delta_never_calls_proxmox(self):
        self.ingest()
        meta = dict(migration_id="m1", disk_id="disk0", sequence=1,
                    reference_from="r0", reference_to="r1", virtual_size=32)
        for key, value in (("disk_id", "disk1"), ("migration_id", "other"),
                           ("sequence", 2), ("reference_from", "old"), ("virtual_size", 64)):
            with self.subTest(key=key):
                changed = dict(meta, **{key: value})
                self.input.write_text(json.dumps(changed))
                with patch("hv2pve._pve") as pve:
                    with self.assertRaises(SafetyError):
                        hv2pve.cmd_apply_proxmox_delta(self.args(disk_index=0, metadata=self.input, payload="unused"))
                    pve.assert_not_called()

    def test_failed_remote_write_does_not_advance_reference(self):
        self.ingest()
        self.input.write_text(json.dumps(dict(migration_id="m1", disk_id="disk0", sequence=1,
                             reference_from="r0", reference_to="r1", virtual_size=32)))
        remote = Mock()
        remote.apply_delta_to_volume.side_effect = RuntimeError("injected write failure")
        before = self.path.read_bytes()
        with patch("hv2pve._pve", return_value=remote):
            with self.assertRaises(RuntimeError):
                hv2pve.cmd_apply_proxmox_delta(self.args(disk_index=0, metadata=self.input, payload="unused"))
        self.assertEqual(self.path.read_bytes(), before)
