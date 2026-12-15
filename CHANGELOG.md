# Changelog

## Unreleased

### Fixed

- Validate every delta range/hash and payload/target bounds before writing;
  preserve range/payload pairing for unsorted metadata, handle short writes,
  and verify destination readback after flushing.
- Use one shared local/remote delta writer and reject volumes not attached to
  the selected Proxmox VM. Recheck stopped state after artifact transfer.
- Require the next pending sequence and matching migration/reference chain;
  retain cutover phase when registering the final post-shutdown sync and reject
  stale final-sync attestations.
- Bind native disk bundles to recorded migration, disk, sequence and references.
- Close the native payload stream before publishing it on Windows.
- Require pinned SSH host keys and noninteractive authentication by default.

### Added

- Staged Hyper-V to Proxmox migration controller and atomic migration-state model.
- Hyper-V discovery, production/RCT reference-point creation, baseline and incremental reference-point export tooling.
- Native .NET 8 RCT helper wrapping `QueryChangesVirtualDisk`, read-only virtual-disk attachment, logical-range packing, and SHA-256 metadata.
- WMI-vs-native RCT comparison harness for validating equivalent logical changed-range coverage on real Hyper-V hosts.
- Proxmox baseline seed/import, isolated test workflow, Ceph/RBD logical delta application, production VNet activation, and rollback isolation.
- Appliance, Hyper-V source, and read-only Ceph/RBD preflight scripts.
- Live validation gate documentation covering baseline, three online delta cycles, cutover, and rollback rehearsal.
- CI for Python, shell syntax, PowerShell parsing, and the native .NET RCT helper.

### Safety

- Source VMs are never automatically deleted.
- Destination test boot is refused on the production VNet.
- Delta application requires a stopped Proxmox destination.
- Cutover requires isolated test validation, verified synchronization, exact-name authorization, and source shutdown.
- Rollback stops and re-isolates the destination before the Hyper-V source can restart.
- RCT logical offsets are never treated as VHDX container-file offsets.
