# Path to a 300-VM migration

HV2PVE is still an engineering/lab MVP. This document separates locally tested
behavior from the evidence and orchestration needed for a fleet migration.
No environment addresses, workload inventory or destination storage design are
assumed from the old home-lab appliance notes.

## Code hardening completed

- Complete bundle prevalidation, target-capacity checks, short-write handling,
  fsync and changed-range readback in one shared local/remote implementation.
- Migration/disk/reference/sequence binding before native delta application.
- Actual Proxmox volume-attachment checks and stopped-state rechecks.
- Correct final-sync state transitions and rejection of pre-shutdown/stale syncs.
- Windows payload handle closure before publication; strict SSH trust defaults.
- Regression coverage using local raw files, injected corruption/write failures,
  remote CLI execution, and mocked controller/backend operations.

These checks do not prove Windows RCT capture or migration on real Proxmox/Ceph.

## Inputs required before the first live rehearsal

1. Intended environment: Hyper-V hosts/cluster and receiving Proxmox cluster.
2. Exact host/guest versions, Proxmox version and destination storage backend.
3. Authorized administrative connections via secure handoff, with verified host
   keys. Never put credentials into migration manifests or project notes.
4. A disposable source VM, including its production network and a genuinely
   isolated destination network. Use an ordinary workload representative of
   the first supported class; add more classes after the first successful test.
5. Staging and destination capacity, transfer path, backups, application checks,
   acceptable downtime, and an explicit rehearsal/cutover maintenance window.

## First live proof

Follow [live-validation.md](live-validation.md): preflight, online baseline,
seed, isolated boot, three known-write sync cycles, malformed/interrupted bundle
rejection, cutover timing and rollback rehearsal. Preserve versions, migration
IDs, references, per-disk hashes, application checks and observed timings.

Prove native frozen-disk/reference-point pairing and logical range coverage.
WMI reference-point export is an implemented capture path, but its export
artifacts are not native delta bundles; prove the chosen destination application
path explicitly. Never use a healthy WMI export alone as proof of delta replay.

## Engineering gates before fleet automation

- Replace source-stop/operator flags with fresh source observations at handoff,
  while retaining explicit cutover authorization.
- Persist per-disk application receipts and require complete disk coverage
  before advancing the authoritative reference. Current `--verified` is manual.
- Serialize state transitions and protect the Proxmox destination throughout
  writes against controller concurrency, HA starts and manual reconfiguration.
- Make transport/work directories unique per migration, disk and sequence;
  define restart/retry/cleanup policy without discarding pending references.
- Establish a tested support matrix: Gen 1/2, BIOS/UEFI/Secure Boot, boot drivers,
  guest types, checkpoint chains, multi-disk/controller order, multi-NIC/VLAN,
  TPM/BitLocker, passthrough/shared disks and clustered applications. The current
  seed configures one NIC; unsupported topologies must be rejected or handled
  explicitly, never silently accepted as complete migrations.
- Prove each destination storage type. Existing RBD/raw-device handling does
  not establish generic support for every Proxmox file-backed storage layout.
- Define rollback data reconciliation. Restarting the retained source does not
  bring back writes accepted by the destination after cutover.

## Rollout after proof

Inventory all 300 VMs read-only by stable Hyper-V VM ID, host/cluster placement,
guest/firmware, disk sizes/types, network identity, dependency group, owner,
backup and downtime requirement. Reconcile unique identities across clustered
hosts and classify exceptions before scheduling.

Start with one low-impact approved workload, then a small dependency-aware
wave. Increase seed/sync concurrency only from measured throughput and source,
staging and destination headroom. Keep cutover authorization per workload or an
explicit reviewed wave; never boot every copied destination on production.

For each VM, record baseline bytes/time, changed bytes per cycle, transfer/apply
rate and boot/application-check duration. Online syncing must converge faster
than that workload changes. Estimate cutover time from final changed bytes,
measured transfer/apply rate, shutdown and boot/application validation; no fixed
"near-zero downtime" promise is justified before those measurements.

A resumable fleet queue, bounded concurrency, dependency ordering, reporting
and wave approvals are subsequent engineering work. A passing single-VM test
is the prerequisite, not evidence that 300-VM unattended operation exists.
