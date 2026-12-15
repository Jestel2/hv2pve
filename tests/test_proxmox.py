from __future__ import annotations

import unittest
from unittest.mock import patch
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))

from proxmox import ProxmoxSSH, ProxmoxLocal


class ProxmoxTests(unittest.TestCase):
    def test_storage_lookup_uses_supported_proxmox_api(self):
        script=ProxmoxSSH('pve.example')._rbd_map_script('ceph:vm-101-disk-0')
        self.assertIn('pvesh get',script)
        self.assertNotIn('pvesm config',script)

    def test_local_transport_refuses_non_admin_or_remote_target(self):
        with patch('proxmox.os.geteuid',return_value=1000):
            with self.assertRaises(PermissionError):
                ProxmoxLocal('localhost')
        with patch('proxmox.os.geteuid',return_value=0), patch('proxmox.shutil.which',return_value='/usr/sbin/qm'):
            with self.assertRaises(ValueError):
                ProxmoxLocal('remote.invalid')
    def test_bridge_replacement_preserves_other_options(self) -> None:
        value = "e1000=AA:BB:CC:DD:EE:FF,bridge=hv2pve-test,firewall=1"
        updated = ProxmoxSSH.with_bridge(value, "vlan60")
        self.assertIn("bridge=vlan60", updated)
        self.assertNotIn("bridge=hv2pve-test", updated)
        self.assertIn("firewall=1", updated)
        self.assertIn("AA:BB:CC:DD:EE:FF", updated)


    def test_ssh_requires_pinned_host_and_noninteractive_authentication(self):
        argv = ProxmoxSSH("pve.example")._ssh_base()
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("BatchMode=yes", argv)

    def test_delta_refuses_volume_not_attached_to_selected_vm(self):
        pve = ProxmoxSSH("pve.example")
        with patch.object(pve, "require_stopped"), patch.object(pve, "config", return_value={
            "scsi0": "ceph:vm-101-disk-0", "unused0": "ceph:vm-102-disk-0"
        }), patch.object(pve, "copy_to_host") as transfer:
            with self.assertRaisesRegex(ValueError, "not attached"):
                pve.apply_delta_to_volume(vmid=101, volume="ceph:vm-102-disk-0",
                    metadata_path="unused", payload_path="unused", remote_script_path="unused")
            transfer.assert_not_called()

    def test_remote_writer_module_shipped_and_vm_rechecked_before_apply(self):
        pve = ProxmoxSSH("pve.example")
        script = Path(__file__).resolve().parents[1] / "controller" / "remote_apply_delta.py"
        events = []
        with patch.object(pve, "require_stopped", side_effect=lambda vmid: events.append("stopped")), \
             patch.object(pve, "config", return_value={"sata0": "ceph:vm-101-disk-0,size=32G"}), \
             patch.object(pve, "mkdir"), patch.object(pve, "remove"), \
             patch.object(pve, "copy_to_host", side_effect=lambda *args: events.append(str(args[0]))), \
             patch.object(pve, "map_volume", return_value=("/dev/rbd0", False)), \
             patch.object(pve, "command", side_effect=lambda *args, **kwargs: events.append("apply") or "{}"):
            pve.apply_delta_to_volume(vmid=101, volume="ceph:vm-101-disk-0",
                metadata_path="meta", payload_path="payload", remote_script_path=script)
        self.assertIn(str(script.with_name("delta.py")), events)
        self.assertEqual(events[-2:], ["stopped", "apply"])

if __name__ == "__main__":
    unittest.main()
