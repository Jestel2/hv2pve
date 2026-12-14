import concurrent.futures
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from workspace import Workspace, Conflict
from state import MigrationState


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inventory = self.root / "inventory.json"
        self.inventory.write_text(json.dumps({"observed_at": "2026-12-12T00:00:00+00:00", "sources": [
            {"id": "source-1", "name": "guest", "host": "hyperv", "generation": 2, "processor_count": 2,
             "memory_startup_bytes": 2147483648, "disks": [{"Path": "guest.vhdx", "VirtualSizeBytes": 17179869184}]}],
            "destinations": [], "storages": ["store"]}))
        self.workspace = Workspace(self.root / "workspace", self.inventory)

    def tearDown(self):
        self.temp.cleanup()

    def test_create_persists_controller_state_without_baseline_or_destination(self):
        result = self.workspace.create({"source_id": "source-1", "guest_profile": "windows-11"})
        state = MigrationState.load(self.workspace.states / (result["id"] + ".json"))
        self.assertEqual(state.phase, "DISCOVERED")
        self.assertFalse(state.validation["baseline_verified"])
        self.assertIsNone(state.destination["proxmox_vmid"])
        self.assertEqual(result["guest_profile"], "windows-11")
        self.assertNotIn("disks", result)
        self.assertFalse(self.workspace.preflight(result["id"])["execution_enabled"])

    def test_default_and_custom_destination_names_are_persisted(self):
        default = self.workspace.create({"source_id": "source-1"})
        self.assertEqual(default["destination_name"], "guest-DEST")

        custom_workspace = Workspace(self.root / "custom-workspace", self.inventory)
        custom = custom_workspace.create({"source_id": "source-1", "destination_name": "lab-guest-test-2"})
        state = MigrationState.load(custom_workspace.states / (custom["id"] + ".json"))
        self.assertEqual(custom["destination_name"], "lab-guest-test-2")
        self.assertEqual(state.destination["name"], "lab-guest-test-2")
        check = next(c for c in custom_workspace.preflight(custom["id"])["checks"] if c["name"] == "Destination name")
        self.assertTrue(check["passed"])

    def test_existing_or_invalid_destination_names_are_rejected_before_record_creation(self):
        data = json.loads(self.inventory.read_text())
        data["destinations"] = [{"vmid": 42, "name": "already-used", "node": "pve", "status": "stopped"}]
        self.inventory.write_text(json.dumps(data))
        for name in ("already-used", "bad name", "../escape", "-invalid", "x" * 101):
            with self.subTest(name=name):
                with self.assertRaises((ValueError, Conflict)):
                    self.workspace.create({"source_id": "source-1", "destination_name": name})
        self.assertEqual(self.workspace.all_states(), [])

    def test_default_destination_name_collision_is_rejected(self):
        data = json.loads(self.inventory.read_text())
        data["destinations"] = [{"vmid": 103, "name": "guest-DEST", "node": "pve", "status": "running"}]
        self.inventory.write_text(json.dumps(data))
        with self.assertRaisesRegex(Conflict, "already exists"):
            self.workspace.create({"source_id": "source-1"})
        self.assertEqual(self.workspace.all_states(), [])

    def test_preflight_detects_name_collision_added_after_record_creation(self):
        record = self.workspace.create({"source_id": "source-1", "destination_name": "selected-target"})
        data = json.loads(self.inventory.read_text())
        data["destinations"] = [{"vmid": 103, "name": "selected-target", "node": "pve", "status": "stopped"}]
        self.inventory.write_text(json.dumps(data))
        check = next(c for c in self.workspace.preflight(record["id"])["checks"] if c["name"] == "Destination name")
        self.assertFalse(check["passed"])

    def test_concurrent_create_has_exactly_one_record(self):
        def create():
            try:
                return self.workspace.create({"source_id": "source-1"})["id"]
            except Conflict:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: create(), range(4)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(len(self.workspace.all_states()), 1)

    def test_unknown_sources_and_secret_settings_are_rejected(self):
        with self.assertRaises(ValueError):
            self.workspace.create({"source_id": "missing"})
        with self.assertRaises(ValueError):
            self.workspace.save_environment({"password": "unused"})
        with self.assertRaises(ValueError):
            self.workspace.save_environment({"test_vnet": "test", "production_vnet": "test"})
        with self.assertRaises(ValueError):
            self.workspace.save_environment({"proxmox_host": "host; command"})

    def test_settings_survive_new_workspace_instance(self):
        self.workspace.save_environment({"name": "Environment", "proxmox_host": "target", "storage": "store"})
        self.assertEqual(Workspace(self.workspace.root, self.inventory).environment()["storage"], "store")

    def test_missing_production_mapping_does_not_pass_network_check(self):
        self.workspace.save_environment({"test_vnet": "isolated"})
        record = self.workspace.create({"source_id": "source-1"})
        report = self.workspace.preflight(record["id"])
        network = next(c for c in report["checks"] if c["name"] == "Network isolation")
        self.assertFalse(network["passed"])

    def test_paths_and_symlinked_state_are_rejected(self):
        with self.assertRaises(ValueError):
            self.workspace.state("../outside")
        result = self.workspace.create({"source_id": "source-1"})
        path = self.workspace.states / (result["id"] + ".json")
        path.unlink()
        path.symlink_to(self.inventory)
        with self.assertRaises(ValueError):
            self.workspace.state(result["id"])
