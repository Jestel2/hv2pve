# Operational runbook

## Baseline on Hyper-V

```powershell
$repo = 'C:\hv2pve'
$work = 'D:\hv2pve-export'
$vm = 'TEST-VM'

& "$repo\hyperv\scripts\discover.ps1" -VMName $vm -OutputPath "$work\discovery.json"
& "$repo\hyperv\scripts\rct-baseline.ps1" -VMName $vm -DestinationPath $work -StatePath "$work\migration-state.json"
```

Transfer the state and export directory to `/migrate/incoming` on the controller.

## Ingest and seed

```bash
STATE=/migrate/state/test-vm.json
hv2pve ingest-baseline --input /migrate/incoming/migration-state.json --state "$STATE"
hv2pve validate-state --state "$STATE"
hv2pve status --state "$STATE"

hv2pve seed-plan --state "$STATE" --storage ceph-vm --test-vnet YOUR_ISOLATED_VNET
```

After review:

```bash
hv2pve seed \
  --state "$STATE" \
  --storage ceph-vm \
  --test-vnet YOUR_ISOLATED_VNET \
  --production-vnet SOURCE_PRODUCTION_VNET \
  --pve-host 10.20.99.37 \
  --identity-file ~/.ssh/hv2pve_pve
```

## Isolated test

```bash
hv2pve test-start --state "$STATE" --pve-host 10.20.99.37 --identity-file ~/.ssh/hv2pve_pve
# validate VM manually / with service-specific tests
hv2pve test-stop --state "$STATE" --pve-host 10.20.99.37 --identity-file ~/.ssh/hv2pve_pve
hv2pve mark-tested --state "$STATE" --guest-boot-verified --application-verified
```

## Online sync

Create a new source sync export:

```powershell
& C:\hv2pve\hyperv\scripts\rct-sync.ps1 `
  -VMName 'TEST-VM' `
  -MigrationId 'MIGRATION-ID' `
  -BaseReferencePointInstanceID 'CURRENT-RP-ID' `
  -DestinationPath 'D:\hv2pve-export' `
  -Sequence 1 `
  -OutputPath 'D:\hv2pve-export\sync-000001.json'
```

Transfer the sync metadata and artifacts to the controller. The sequence must be
exactly one greater than the authoritative sequence, and the base reference must
match current state. Ingest before applying data:

```bash
hv2pve ingest-sync --state "$STATE" --input /migrate/incoming/sync-000001.json
```

For the native bundle path, the packer's `DiskId` must match the recorded
`destination.disk_map` identifier (`disk0`, `disk1`, ...). Apply each disk bundle
with its own metadata and payload, while the destination is stopped:

```bash
hv2pve apply-proxmox-delta \
  --state "$STATE" --disk-index 0 \
  --metadata /migrate/incoming/disk0/delta.json \
  --payload /migrate/incoming/disk0/delta.bin \
  --pve-host YOUR_VERIFIED_PVE_HOST --identity-file ~/.ssh/hv2pve_pve
```

Native capture still requires the frozen-disk/reference-point pairing to pass
live validation. WMI reference-point export produces export artifacts; it does
not automatically create a native delta bundle. Do not substitute those files
for `delta.bin`. Its destination application path must be validated separately.

After applying and verifying **every** source disk, commit once:

```bash
hv2pve register-sync --state "$STATE" --sequence 1 --reference-point NEW_RP --verified
```

On source, commit old reference point cleanup:

```powershell
.\hyperv\scripts\commit-sync.ps1 -VMName 'TEST-VM' -OldReferencePointInstanceID OLD_RP -NewReferencePointInstanceID NEW_RP -ConfirmNewReferencePoint NEW_RP
```

## Cutover

```bash
# Include --cutover-ready when registering the last online sync, not a second
# registration of a sequence which was already committed.
hv2pve register-sync --state "$STATE" --sequence N --reference-point RP_N --verified --cutover-ready
hv2pve cutover-plan --state "$STATE"
hv2pve authorize-cutover --state "$STATE" --confirm 'TEST-VM'
```

Stop source with `cutover-source.ps1`, then:

```bash
hv2pve mark-source-stopped --state "$STATE" --confirm 'TEST-VM'
# Capture a NEW post-shutdown sync with sequence N+1, transfer its artifacts,
# then ingest, apply EVERY disk and verify the result.
hv2pve ingest-sync --state "$STATE" --input /migrate/incoming/final-sync.json
# apply-proxmox-delta for every native disk bundle, or validated WMI data path
hv2pve register-sync --state "$STATE" --sequence NEXT_SEQUENCE --reference-point FINAL_RP --verified
hv2pve mark-final-sync --state "$STATE" --verified
hv2pve activate-production --state "$STATE" --pve-host 10.20.99.37 --identity-file ~/.ssh/hv2pve_pve
# validate production services
hv2pve mark-cutover-complete --state "$STATE" --network-verified --guest-verified --application-verified
```

## Rollback

```bash
hv2pve rollback-plan --state "$STATE"
hv2pve begin-rollback --state "$STATE" --confirm 'TEST-VM' --pve-host 10.20.99.37 --identity-file ~/.ssh/hv2pve_pve
```

Then start Hyper-V source using `start-source-rollback.ps1`, validate it, and run:

```bash
hv2pve mark-rolled-back --state "$STATE" --confirm 'TEST-VM'
```

## Operator attestations and exclusive access

`--verified`, `mark-source-stopped`, and guest/application validation flags are
operator attestations. They do not query Hyper-V power state or application
health automatically. Check the real source immediately before activation.
Neither a saved state file nor a passing unit test proves live migration safety.

Use only one controller operation at a time per migration/VM. Do not let HA,
schedules, or another operator start or reconfigure the destination during
capture/application. Current checks are point-in-time checks, not an exclusive
Proxmox lock held across the entire transaction.

Keep transferred payloads immutable while validation/application is running.
Disk I/O failures can leave a partially applied delta. Keep the destination off,
retain the previous source reference point, and replay the exact complete bundle
or reseed. Do not register a failed sync or boot the partially updated guest.

Proxmox SSH and file transfer now require a pinned, independently verified host
key and noninteractive authentication. Provision trust through the approved
administrative workflow before preflight; missing trust must fail closed.
