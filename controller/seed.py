from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from process import CommandError, run
from proxmox import ProxmoxSSH
from state import MigrationState
from guests import PROFILES, guest_plan, identify_guest

VIRTUAL_DISK_EXTENSIONS = {".vhd", ".vhdx", ".avhd", ".avhdx"}


@dataclass(frozen=True)
class ExportedDisk:
    source_path: str
    exported_path: Path
    virtual_size: int | None
    controller_type: str | None
    controller_number: int | None
    controller_location: int | None


def _field(obj: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in obj:
            return obj[name]
    return default


def exported_disk_candidates(export_root: str | Path) -> list[Path]:
    root = Path(export_root)
    if not root.exists():
        raise FileNotFoundError(root)
    return sorted(
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in VIRTUAL_DISK_EXTENSIONS
    )


def resolve_exported_disks(state: MigrationState, export_root: str | Path | None = None) -> list[ExportedDisk]:
    source_disks = list(state.source.get("disks") or [])
    if not source_disks:
        raise ValueError("source disk inventory is empty")
    root_value = export_root or state.baseline.get("export_root")
    if not root_value:
        raise ValueError("baseline export_root is not recorded")
    root = Path(root_value)
    candidates = exported_disk_candidates(root)
    if not candidates:
        raise ValueError(f"no exported VHD/VHDX files found under {root}")
    # Recovery backup exports may include an unchanged parent whose basename
    # matches the source plus an AVHDX leaf containing the actual captured
    # state. Selecting the parent would silently seed an older disk view.
    # QEMU on the rehearsal host also rejects differencing VHDX images. Require
    # a standalone export directory produced by Hyper-V chain conversion;
    # retain the original backup chain separately for receipts and replay.
    if any(p.suffix.lower() in {".avhd", ".avhdx"} for p in candidates):
        raise ValueError(
            "checkpoint chains must be flattened into standalone VHD/VHDX disks "
            "before destination seeding; do not import a matching parent alone"
        )
    if len(candidates) != len(source_disks):
        raise ValueError(
            f"one-to-one disk mapping requires exactly {len(source_disks)} exported disks; "
            f"found {len(candidates)}"
        )

    resolved: list[ExportedDisk] = []
    used: set[Path] = set()
    for index, disk in enumerate(source_disks):
        source_path = str(_field(disk, "Path", "path", default=""))
        if not source_path:
            raise ValueError(f"source disk {index} has no path")
        source_name = Path(source_path.replace("\\", "/")).name.lower()
        exact = [p for p in candidates if p.name.lower() == source_name and p not in used]
        if len(exact) == 1:
            chosen = exact[0]
        elif len(exact) > 1:
            raise ValueError(f"ambiguous export mapping for {source_path}: {exact}")
        else:
            remaining = [p for p in candidates if p not in used]
            if len(source_disks) == 1 and len(remaining) == 1:
                chosen = remaining[0]
            else:
                # Hyper-V reference-point exports can rename leaf files. As a guarded
                # fallback, match the original stem only when it is unique.
                stem = Path(source_name).stem.lower()
                fuzzy = [p for p in remaining if Path(p.name).stem.lower().startswith(stem)]
                if len(fuzzy) != 1:
                    raise ValueError(
                        f"could not uniquely map source disk {source_path}; candidates={remaining}"
                    )
                chosen = fuzzy[0]
        used.add(chosen)
        resolved.append(
            ExportedDisk(
                source_path=source_path,
                exported_path=chosen,
                virtual_size=_field(disk, "VirtualSizeBytes", "virtual_size_bytes"),
                controller_type=_field(disk, "ControllerType", "controller_type"),
                controller_number=_field(disk, "ControllerNumber", "controller_number"),
                controller_location=_field(disk, "ControllerLocation", "controller_location"),
            )
        )
    if len(used) != len(candidates):
        raise ValueError("not every exported disk maps to exactly one source disk")
    return resolved


def inspect_guest_identity(disk_path: str | Path) -> dict[str, str]:
    """Read-only libguestfs inspection; unknown/ambiguous roots stay unknown."""
    try:
        result = run(["virt-inspector", "-a", str(disk_path)], timeout=600)
    except (FileNotFoundError, CommandError):
        return {"family": "unknown", "profile": "unknown"}
    return identify_guest(result.stdout)


def inspect_guest_os(disk_path: str | Path) -> str:
    return inspect_guest_identity(disk_path)["family"]


def seed_destination(
    state: MigrationState,
    *,
    pve: ProxmoxSSH,
    storage: str,
    test_vnet: str,
    production_vnet: str,
    export_root: str | Path | None = None,
    vmid: int | None = None,
    guest_os: str = "auto",
    staging_root: str = "/var/lib/vz/hv2pve",
    cleanup_on_failure: bool = True,
    guest_profile: str | None = None,
    confirmed_guest_checks: set[str] | None = None,
    destination_name: str | None = None,
) -> dict[str, Any]:
    if test_vnet == production_vnet:
        raise ValueError("test_vnet and production_vnet must be different")
    disks = resolve_exported_disks(state, export_root)
    source = state.source
    if guest_os == "auto" and not guest_profile:
        identity = inspect_guest_identity(disks[0].exported_path)
        guest_os = identity["family"]
        if identity["profile"] in PROFILES:
            guest_profile = identity["profile"]
    profile_plan = guest_plan(guest_profile, source, confirmed_guest_checks) if guest_profile else None
    if profile_plan and profile_plan["blockers"]:
        raise ValueError("guest preparation blocked: " + "; ".join(profile_plan["blockers"]))
    profile = PROFILES[guest_profile] if guest_profile else None
    name = str(destination_name or state.destination.get("name") or source.get("vm_name") or f"hv2pve-{state.migration_id[:8]}").strip()
    if not name or len(name) > 100 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("destination name must be 1-100 letters, digits, dots, underscores or hyphens and start with a letter or digit")
    generation = int(source.get("generation") or 2)
    cores = int(source.get("processor_count") or source.get("ProcessorCount") or 2)
    memory_bytes = int(
        source.get("memory_startup_bytes")
        or source.get("MemoryStartupBytes")
        or source.get("memory_assigned_bytes")
        or (4 * 1024**3)
    )
    memory_mb = max(512, memory_bytes // (1024 * 1024))
    first_network = (source.get("networks") or [{}])[0]
    mac = _field(first_network, "MacAddress", "mac_address")
    mac = str(mac) if mac else None
    if mac and len(mac) == 12 and ":" not in mac:
        mac = ":".join(mac[i:i+2] for i in range(0, 12, 2))

    if profile:
        if guest_os not in {"auto", profile.family}:
            raise ValueError("guest OS conflicts with the selected profile")
        guest_os = profile.family
    elif guest_os == "auto":
        guest_os = inspect_guest_os(disks[0].exported_path)
    if guest_os not in {"windows", "linux", "unknown"}:
        raise ValueError("guest_os must be auto, windows, linux, or unknown")
    # Compatibility-first. A migrated Windows guest already knows AHCI/E1000;
    # it may not have Proxmox VirtIO drivers yet.
    nic_model = "e1000" if guest_os in {"windows", "unknown"} else "virtio"
    disk_bus = "sata" if guest_os in {"windows", "unknown"} else "scsi"
    if profile:
        nic_model, disk_bus = profile.nic_model, profile.disk_bus
    if disk_bus == "sata" and len(disks) > 6:
        raise ValueError("compatibility SATA seed supports at most 6 disks; install VirtIO first")

    vmid = vmid or pve.next_vmid()
    existing = pve.cluster_vms()
    if any(int(x.get("vmid", -1)) == vmid for x in existing):
        raise ValueError(f"destination VMID {vmid} already exists")
    if any(x.get("name") == name for x in existing):
        raise ValueError(f"destination VM name {name!r} already exists")

    remote_dir = f"{staging_root.rstrip('/')}/{state.migration_id}"
    created = False
    disk_map: dict[str, Any] = {}
    try:
        pve.mkdir(remote_dir)
        pve.create_destination(
            vmid=vmid,
            name=name,
            generation=generation,
            cores=cores,
            memory_mb=memory_mb,
            test_bridge=test_vnet,
            mac_address=mac,
            nic_model=nic_model,
            efi_storage=storage,
        )
        created = True
        if profile and profile.requires_tpm2:
            pve.add_tpm2(vmid, storage)
        for index, disk in enumerate(disks):
            remote_path = f"{remote_dir}/disk-{index}{disk.exported_path.suffix.lower()}"
            pve.copy_to_host(disk.exported_path, remote_path)
            volume = pve.import_disk(vmid, remote_path, storage)
            pve.verify_import(vmid, volume, remote_path)
            slot = f"{disk_bus}{index}"
            pve.attach_disk(vmid, slot, volume)
            disk_map[str(index)] = {
                "disk_id": f"disk{index}",
                "source_path": disk.source_path,
                "exported_path": str(disk.exported_path),
                "volume": volume,
                "slot": slot,
                "virtual_size": disk.virtual_size,
            }
            pve.remove(remote_path)
        pve.set_boot_order(vmid, f"{disk_bus}0")
        pve.snapshot(vmid, "hv2pve-baseline")
        return {
            "name": name,
            "proxmox_node": pve.host,
            "proxmox_vmid": vmid,
            "guest_os": guest_os,
            "disk_bus": disk_bus,
            "nic_model": nic_model,
            "test_vnet": test_vnet,
            "production_vnet": production_vnet,
            "disk_map": disk_map,
            "pristine_snapshot": "hv2pve-baseline",
            "pristine_reference_point": state.sync.get("authoritative_reference_point"),
            **({"guest_profile": profile.id, "guest_qualification": profile.qualification,
                "guest_preparation": profile_plan} if profile else {}),
        }
    except Exception:
        if created and cleanup_on_failure:
            try:
                pve.destroy(vmid)
            except Exception:
                pass
        raise
