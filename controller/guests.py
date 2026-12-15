"""Guest-specific isolated seed plans; never claim production qualification.

Profiles describe hardware and checks needed for a stopped disposable clone.
Confirmations attest completed preparation; they never contain recovery secrets.
The caller must enforce blockers before allocating a destination VM.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class GuestProfile:
    id: str
    name: str
    family: str
    disk_bus: str
    nic_model: str
    checks: tuple[str, ...]
    notes: tuple[str, ...]
    qualification: str = "unqualified"
    requires_tpm2: bool = False


PROFILES = {
    "windows-server": GuestProfile(
        "windows-server", "Windows Server", "windows", "sata", "e1000",
        ("boot-drivers", "windows-recovery", "windows-roles", "network-mapping", "isolated-clone"),
        ("Verify AHCI/E1000 boot support or prepare the clone with offline conversion.",
         "Check AD DS, clustering, RDS and application roles before isolated testing.",
         "Keep recovery material in the managed secret system; changing virtual hardware may trigger recovery.")),
    "windows-11": GuestProfile(
        "windows-11", "Windows 11", "windows", "sata", "e1000",
        ("boot-drivers", "windows-recovery", "secure-boot", "network-mapping", "isolated-clone"),
        ("Requires Generation 2, at least 2 vCPUs, 4 GiB RAM and a 64 GiB OS disk.",
         "A new destination TPM 2.0 does not preserve source TPM-sealed keys.",
         "Verify CPU support, Secure Boot and BitLocker recovery before testing; never bypass OS requirements."),
        requires_tpm2=True),
    "rocky-linux": GuestProfile(
        "rocky-linux", "Rocky Linux", "linux", "scsi", "virtio",
        ("boot-drivers", "linux-boot", "network-mapping", "isolated-clone"),
        ("Verify virtio_pci, virtio_scsi and virtio_net in the clone's initramfs; rebuild with dracut if needed.",
         "Preserve UUID/LVM mounts; verify GRUB/UEFI, Secure Boot signatures and SELinux enforcing.",
         "Map NetworkManager connections by MAC; Hyper-V interface names may change.")),
    "alma-linux": GuestProfile(
        "alma-linux", "AlmaLinux", "linux", "scsi", "virtio",
        ("boot-drivers", "linux-boot", "network-mapping", "isolated-clone"),
        ("Verify virtio_pci, virtio_scsi and virtio_net in the clone's initramfs; rebuild with dracut if needed.",
         "Preserve UUID/LVM mounts; verify GRUB/UEFI, Secure Boot signatures and SELinux enforcing.",
         "Map NetworkManager connections by MAC; Hyper-V interface names may change.")),
}
CHECKS = sorted({check for profile in PROFILES.values() for check in profile.checks})


def profile_catalog() -> list[dict[str, Any]]:
    return [asdict(profile) for profile in PROFILES.values()]


def identify_guest(xml: str) -> dict[str, str]:
    """Inspect one OS root. Ambiguous/malformed inspection never selects a profile."""
    try:
        roots = ET.fromstring(xml).findall(".//operatingsystem")
        if len(roots) != 1:
            return {"family": "unknown", "profile": "unknown"}
        root = roots[0]
        kind = (root.findtext("type") or "").lower()
        distro = (root.findtext("distro") or "").lower()
        product = (root.findtext("product_name") or "").lower()
        osinfo = (root.findtext("osinfo") or "").lower()
    except ET.ParseError:
        return {"family": "unknown", "profile": "unknown"}
    if kind == "windows" or distro == "windows":
        profile = "windows-server" if "windows server" in product else (
            "windows-11" if "windows 11" in product or osinfo == "win11" else "unknown")
        return {"family": "windows", "profile": profile}
    if kind == "linux":
        profile = "rocky-linux" if distro in {"rocky", "rockylinux", "rocky-linux"} else (
            "alma-linux" if distro in {"alma", "almalinux", "alma-linux"} else "unknown")
        return {"family": "linux", "profile": profile}
    return {"family": "unknown", "profile": "unknown"}


def guest_plan(profile_id: str, source: dict[str, Any], confirmed: set[str] | None = None) -> dict[str, Any]:
    """Build a read-only plan. Unknown facts block isolated allocation for Windows 11."""
    if profile_id not in PROFILES:
        raise ValueError(f"unknown guest profile: {profile_id}")
    profile = PROFILES[profile_id]
    confirmed = confirmed or set()
    if confirmed - set(CHECKS):
        raise ValueError("unknown preparation confirmation")
    blockers = [f"Confirm completed preparation: {check}" for check in profile.checks if check not in confirmed]
    generation = int(source.get("generation") or 2)
    if generation not in {1, 2}:
        blockers.append("Source generation must be 1 or 2")
    if profile.requires_tpm2:
        if int(source.get("generation") or 0) != 2:
            blockers.append("Windows 11 requires a Generation 2 source; firmware conversion is not implemented")
        if int(source.get("processor_count") or source.get("ProcessorCount") or 0) < 2:
            blockers.append("Windows 11 requires at least 2 vCPUs")
        memory = int(source.get("memory_startup_bytes") or source.get("MemoryStartupBytes") or 0)
        if memory < 4 * 1024**3:
            blockers.append("Windows 11 requires at least 4 GiB startup RAM")
        disks = source.get("disks") or []
        size = int((disks[0].get("VirtualSizeBytes") or disks[0].get("virtual_size_bytes") or 0) if disks else 0)
        if size < 64 * 1024**3:
            blockers.append("Windows 11 requires a known OS disk of at least 64 GiB")
    return {
        "profile": asdict(profile),
        "hardware": {"generation": generation, "disk_bus": profile.disk_bus,
                     "nic_model": profile.nic_model, "tpm_version": "v2.0" if profile.requires_tpm2 else None},
        "checks": [{"id": check, "confirmed": check in confirmed} for check in profile.checks],
        "blockers": blockers, "ready_for_isolated_seed": not blockers,
        "production_qualified": False,
    }
