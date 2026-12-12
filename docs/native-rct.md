# Native RCT data plane

`native/Hv2Pve.Rct` is a .NET 8 Windows executable wrapping `VirtDisk.dll`.

## Commands

```text
Hv2Pve.Rct info   --disk disk.vhdx
Hv2Pve.Rct query  --disk disk.vhdx --rct-id ID --output ranges.json
Hv2Pve.Rct attach --disk frozen.vhdx
Hv2Pve.Rct detach --disk frozen.vhdx
Hv2Pve.Rct pack   --source-raw \\.\PhysicalDriveN ...
```

## Why attach the disk

`QueryChangesVirtualDisk` returns offsets relative to the logical virtual disk. VHDX is a container format with headers, metadata, allocation tables and payload blocks; logical guest offset 1 GiB is not VHDX file offset 1 GiB.

`pack` reads from the `\\.\PhysicalDriveN` object created by a read-only/no-drive-letter virtual disk attachment. Each logical range gets its own SHA-256 and the complete payload gets a SHA-256.

## WMI versus native range validation

Version-2 metadata/query opens use access mask NONE and keep the backing file
read-only. `info` sets GetInfoOnly; `query` clears it to obtain a query-capable
handle. In the Server 2022 nested lab, the legacy GET_INFO mask returned Win32
error 87; an information-only handle returned access denied from the range API.
The corrected calls built and read both metadata and changed ranges from the
same VHDX. Attachment and point-in-time payload correctness require separate
validation. Recovery-checkpoint creation initialized tracking and generated a
real RCT ID; disabled tracking and an empty ID are not a usable baseline.

Before the native data plane is trusted for migration, compare it with Hyper-V's WMI `GetVirtualDiskChanges` result for the same disk and RCT ID:

```powershell
.\hyperv\scripts\rct-compare.ps1 `
  -DiskPath 'D:\VMs\LAB01\disk.vhdx' `
  -RctId 'RCT-ID-FROM-REFERENCE-POINT' `
  -OutputPath C:\hv2pve-state\rct-compare.json
```

The comparison intentionally normalizes both APIs by sorting and merging overlapping or adjacent ranges before evaluating them. API-specific range segmentation can differ while representing the same changed logical coverage. Validation fails when the normalized coverage differs.

This comparison proves changed-range discovery only. It does **not** by itself prove that a particular frozen VHDX view contains the target reference point's data. That point-in-time pairing is a separate live validation gate before `pack` is allowed to feed a production migration.

## Delta bundle

Metadata contains:

```json
{
  "format_version": 1,
  "migration_id": "...",
  "disk_id": "...",
  "virtual_size": 68719476736,
  "sequence": 4,
  "reference_from": "...",
  "reference_to": "...",
  "ranges": [
    {
      "offset": 1048576,
      "length": 2097152,
      "payload_offset": 0,
      "sha256": "..."
    }
  ],
  "payload_size": 2097152,
  "payload_sha256": "..."
}
```

The shared Linux writer validates the complete payload hash, packed payload
bounds, nonoverlapping logical ranges, and every per-range hash **before any
destination write**. It checks actual target capacity, handles short `pwrite`
results, calls `fsync`, and reads back each changed range to verify its hash.
Unsorted metadata is paired with its own payload offsets before sorting.

`remote_apply_delta.py` imports this same writer. Both files are transferred to
the Proxmox work directory so local and remote validation cannot drift.
Checksum validation is corruption detection, not authentication: use trusted
source capture and transport. See the runbook for exclusive-access requirements
and recovery from a partial write.

## Experimental boundary

The Windows API helper compiles in CI, but the exact pairing between an RCT reference point and the frozen disk image supplied to `native-delta.ps1` must be proven on the target Hyper-V versions. The helper therefore requires an explicit `FrozenDiskPath`; it does not guess that the live VM's VHDX is safe to read as a point-in-time backup.
