# Native RCT data plane

`native/Hv2Pve.Rct` is a .NET 8 Windows executable wrapping `VirtDisk.dll`.
Tagged `v*` releases publish a self-contained `win-x64` single-file helper as
`hv2pve-rct-win-x64.exe`. The authenticated console provisions that release
asset during **Install source tools** and verifies GitHub's SHA256 asset digest
before making it available to the capture scripts. Hyper-V hosts do not need
the .NET SDK or runtime. The release is x64-only.

## Commands

```text
Hv2Pve.Rct info   --disk disk.vhdx
Hv2Pve.Rct query  --disk disk.vhdx --rct-id ID --output ranges.json
Hv2Pve.Rct attach --disk frozen.vhdx
Hv2Pve.Rct detach --disk frozen.vhdx
Hv2Pve.Rct hash   --source-raw \\.\PhysicalDriveN --virtual-size BYTES
Hv2Pve.Rct pack   --source-raw \\.\PhysicalDriveN ...
```

## Why attach the disk

`QueryChangesVirtualDisk` returns offsets relative to the logical virtual disk. VHDX is a container format with headers, metadata, allocation tables and payload blocks; logical guest offset 1 GiB is not VHDX file offset 1 GiB.

`pack` reads from the `\\.\PhysicalDriveN` object created by a read-only/no-drive-letter virtual disk attachment. Each logical range gets its own SHA-256 and the complete payload gets a SHA-256.

`hash` reads exactly the attested logical disk length and rejects premature EOF.
Its full-disk digest can be compared with the stopped destination before boot,
independently of the per-range checksums. It does not hash VHDX container bytes.

## Recovery checkpoint capture

`hyperv/scripts/native-sync.ps1` performs the crash-consistent producer sequence:
validate the same-VM/single-disk RCT base, create a recovery checkpoint, call
native capture, convert that same checkpoint, and validate the returned disk/
RCT identity. It writes a separate `reference.json` conversion receipt alongside
the bundle. Failed jobs or captures retain the exact checkpoint for inspection;
existing output directories and recovery checkpoints are rejected before a
new capture. It never commits/destroys the base reference on the caller's behalf.

`hyperv/scripts/native-delta.ps1` captures before checkpoint conversion. Its
`RecoverySnapshotInstanceID` defaults to `ReferenceTo`, and must identify an
existing recovery checkpoint for the same VM as the RCT base. The current
entry point explicitly supports one disk and rejects ambiguous/multi-disk
snapshots. `FrozenDiskPath` must be that checkpoint's associated disk path and
must differ from the active VM disk path.

Capture verifies a sealed RCT ID before reading, queries native ranges, attaches
the frozen disk read-only without a drive letter, packs logical bytes, and
hashes the entire logical disk. It rechecks the sealed ID/checkpoint ownership
and detaches before publishing payload then metadata. Failures retain diagnostic
files under `.capture` without publishing a usable final metadata file. Existing
output directories are refused before another capture.

Final metadata includes `frozen_capture`: checkpoint/VM identity, disk path,
target RCT ID, logical size and full-disk SHA256. After capture, convert that
same checkpoint and require its returned RCT identity to match this record
before destination application or reference advancement.

`Get-VHD.Attached` can remain true because the frozen parent is still in a
running Hyper-V VM's chain, even after the temporary native physical attachment
is removed. Inspect OS disk mappings to verify native cleanup; do not dismount
the source's parent merely because that flag remains true.

## WMI versus native range validation

Version-2 opens use access mask NONE and keep the backing file
read-only. `info` sets GetInfoOnly; `query` clears it to obtain a query-capable
handle. In the Server 2022 nested lab, the legacy GET_INFO mask returned Win32
error 87; an information-only handle returned access denied from the range API.
The corrected calls also passed read-only attachment, logical-byte packing and
detachment in the Server 2022 lab. Point-in-time payload correctness still
requires the paired capture/destination validation described above.
Recovery-checkpoint creation initialized tracking and generated a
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

### Nested-lab evidence, 2026-12-12

Three consecutive native captures used same-VM recovery checkpoints, native
RCT ranges and read-only physical-disk payload reads. Each converted reference
point matched its frozen capture. Applying the bundles to the stopped isolated
Proxmox destination produced full 16-GiB SHA256 digests matching the frozen
source views: 96 ranges/30,998,528 bytes, 58 ranges/9,633,792 bytes, and
52 ranges/3,768,320 bytes. Captured deterministic write sequences advanced
4248, 4306 and 4359, with matching payload/state hashes.

A truncated first bundle was rejected before target open, and the unchanged
base was compared in full. Replaying the complete first bundle twice produced
the same full destination digest. Active-disk/mismatched-base capture attempts
were rejected without output, and duplicate output was rejected before another
checkpoint was created. These are controlled lab cases, not a qualification of
arbitrary guests, application consistency, production cutover or resumable
network transport.

The Windows helper builds in CI, including prefix/truncation/size contract
tests for its logical-disk digest. Live checkpoint binding, physical attachment,
payload reads and destination equality must still be proven on the intended
Hyper-V versions; CI compilation does not qualify those provider operations.
