from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from guests import PROFILES, guest_plan, identify_guest
from proxmox import ProxmoxSSH
from safety import SafetyError, require_cutover_ready
from seed import seed_destination
from state import MigrationState


class GuestTests(unittest.TestCase):
    def test_inspection_distinguishes_requested_guests(self):
        cases = [("windows", "windows", "Windows Server 2022", "windows-server"),
                 ("windows", "windows", "Windows 11 Pro", "windows-11"),
                 ("linux", "rocky", "Rocky Linux 9", "rocky-linux"),
                 ("linux", "almalinux", "AlmaLinux 9", "alma-linux")]
        for family, distro, name, profile in cases:
            with self.subTest(profile=profile):
                xml = f"<operatingsystems><operatingsystem><type>{family}</type><distro>{distro}</distro><product_name>{name}</product_name></operatingsystem></operatingsystems>"
                self.assertEqual(identify_guest(xml), {"family": family, "profile": profile})

    def test_malformed_ambiguous_and_other_os_do_not_select_profile(self):
        self.assertEqual(identify_guest("bad")["family"], "unknown")
        self.assertEqual(identify_guest("<operatingsystems><operatingsystem/><operatingsystem/></operatingsystems>")["profile"], "unknown")
        xml = "<operatingsystems><operatingsystem><type>linux</type><distro>rhel</distro></operatingsystem></operatingsystems>"
        self.assertEqual(identify_guest(xml), {"family": "linux", "profile": "unknown"})

    def test_windows11_unknown_hardware_blocks_even_with_attestations(self):
        plan = guest_plan("windows-11", {}, set(PROFILES["windows-11"].checks))
        self.assertFalse(plan["ready_for_isolated_seed"])
        self.assertTrue(any("64 GiB" in b for b in plan["blockers"]))
        self.assertTrue(any("4 GiB" in b for b in plan["blockers"]))

    def test_profile_seed_blocks_before_remote_allocation(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "vm.vhdx").touch()
            state = MigrationState("m")
            state.source = {"disks": [{"Path": "vm.vhdx"}]}
            state.baseline = {"export_root": td}
            pve = MagicMock()
            with self.assertRaisesRegex(ValueError, "preparation blocked"):
                seed_destination(state, pve=pve, storage="store", test_vnet="test", production_vnet="prod", guest_profile="rocky-linux")
            self.assertEqual(pve.mock_calls, [])

    def test_auto_detection_does_not_skip_requested_profile_preparation(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "vm.vhdx").touch()
            state = MigrationState("m")
            state.source = {"disks": [{"Path": "vm.vhdx"}]}
            state.baseline = {"export_root": td}
            pve = MagicMock()
            with patch("seed.inspect_guest_identity", return_value={"family": "windows", "profile": "windows-11"}):
                with self.assertRaisesRegex(ValueError, "preparation blocked"):
                    seed_destination(state, pve=pve, storage="store", test_vnet="test", production_vnet="prod")
            self.assertEqual(pve.mock_calls, [])

    def test_failed_tpm_allocation_cleans_up_only_created_clone(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "vm.vhdx").touch()
            state = MigrationState("m")
            state.source = {"vm_name": "vm", "generation": 2, "processor_count": 2,
                            "memory_startup_bytes": 4 * 1024**3,
                            "disks": [{"Path": "vm.vhdx", "VirtualSizeBytes": 64 * 1024**3}]}
            state.baseline = {"export_root": td}
            pve = MagicMock()
            pve.next_vmid.return_value = 123
            pve.cluster_vms.return_value = []
            pve.add_tpm2.side_effect = RuntimeError("TPM storage not supported")
            with self.assertRaisesRegex(RuntimeError, "TPM storage"):
                seed_destination(state, pve=pve, storage="store", test_vnet="test", production_vnet="prod", guest_profile="windows-11", confirmed_guest_checks=set(PROFILES["windows-11"].checks))
            pve.destroy.assert_called_once_with(123)
            pve.copy_to_host.assert_not_called()

    def test_prepared_profiles_select_hardware_and_record_unqualified_status(self):
        for profile_id, profile in PROFILES.items():
            with self.subTest(profile=profile_id), tempfile.TemporaryDirectory() as td:
                Path(td, "vm.vhdx").touch()
                state = MigrationState("m")
                state.source = {"vm_name": "vm", "generation": 2, "processor_count": 2,
                                "memory_startup_bytes": 4 * 1024**3,
                                "disks": [{"Path": "vm.vhdx", "VirtualSizeBytes": 64 * 1024**3}]}
                state.baseline = {"export_root": td}
                pve = MagicMock()
                pve.next_vmid.return_value = 123
                pve.cluster_vms.return_value = []
                pve.import_disk.return_value = "store:disk"
                result = seed_destination(state, pve=pve, storage="store", test_vnet="test", production_vnet="prod", guest_profile=profile_id, confirmed_guest_checks=set(profile.checks))
                self.assertEqual(result["guest_qualification"], "unqualified")
                self.assertEqual(result["disk_bus"], profile.disk_bus)
                self.assertEqual(result["nic_model"], profile.nic_model)
                pve.attach_disk.assert_called_once_with(123, profile.disk_bus + "0", "store:disk")
                if profile_id == "windows-11":
                    pve.add_tpm2.assert_called_once_with(123, "store")
                else:
                    pve.add_tpm2.assert_not_called()

    def test_seed_uses_selected_destination_name_and_refuses_collisions_before_allocation(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "vm.vhdx").touch()
            state = MigrationState("m")
            state.source = {"vm_name": "source-vm", "generation": 2, "processor_count": 2,
                            "memory_startup_bytes": 2 * 1024**3,
                            "disks": [{"Path": r"D:\\vm.vhdx", "VirtualSizeBytes": 1024}]}
            state.destination["name"] = "recorded-target"
            state.baseline = {"export_root": td}
            pve = MagicMock()
            pve.next_vmid.return_value = 123
            pve.cluster_vms.return_value = []
            pve.import_disk.return_value = "store:disk"

            result = seed_destination(state, pve=pve, storage="store", test_vnet="test",
                                      production_vnet="prod", destination_name="selected-target")
            self.assertEqual(result["name"], "selected-target")
            self.assertEqual(pve.create_destination.call_args.kwargs["name"], "selected-target")

            pve.reset_mock()
            pve.next_vmid.return_value = 124
            pve.cluster_vms.return_value = [{"vmid": 99, "name": "already-used"}]
            with self.assertRaisesRegex(ValueError, "destination VM name"):
                seed_destination(state, pve=pve, storage="store", test_vnet="test",
                                 production_vnet="prod", destination_name="already-used")
            pve.mkdir.assert_not_called()
            pve.create_destination.assert_not_called()

    def test_unqualified_profile_cannot_authorize_production(self):
        state = MigrationState("m")
        state.destination["guest_qualification"] = "unqualified"
        with self.assertRaisesRegex(SafetyError, "not production-qualified"):
            require_cutover_ready(state)

    def test_missing_efi_storage_never_creates_destination(self):
        pve = ProxmoxSSH("host")
        pve.command = MagicMock()
        with self.assertRaisesRegex(ValueError, "efi_storage"):
            pve.create_destination(vmid=12, name="vm", generation=2, cores=2, memory_mb=4096, test_bridge="test")
        pve.command.assert_not_called()

    def test_tpm2_allocation_uses_destination_storage(self):
        pve = ProxmoxSSH("host")
        pve.command = MagicMock()
        pve.add_tpm2(12, "store")
        pve.command.assert_called_once_with(["qm", "set", "12", "--tpmstate0", "store:0,version=v2.0"])
