# HV2PVE console setup

The authenticated console supports a fresh installation without lab defaults.
It stores ordinary environment settings and `MigrationState` records under its
private workspace, while the existing read-only receipt preview remains a
separate service.

## Install and first sign-in

Build and install the console on the Linux appliance:

```bash
cd ui
npm ci
npm run check
npm run build
cd ..
sudo bash install/install-ui-console.sh
```

The installer creates `hv2pve-console.service`, running as the dedicated
`hv2pve-console` account on `127.0.0.1:8092`. It does not replace the existing
preview or modify the migration-engine installation. The console has no TLS
certificate configured, so reach it through an SSH local port forward rather
than exposing its HTTP listener to the LAN:

Use the Linux SSH account assigned to you on the appliance and a key that
account accepts. In the example below, `OPERATOR` and `APPLIANCE` are
placeholders; do not type those words literally. A public-key authentication
failure means the tunnel is not open yet.

```bash
ssh -L 8092:127.0.0.1:8092 OPERATOR@APPLIANCE
```

Open `http://127.0.0.1:8092`. First-account creation is enabled by the service
only while `operator.json` is absent. The account record stores a salted scrypt
verifier; sessions are random, memory-only tokens that expire after eight hours
and are invalidated when the service restarts. Keep
`/var/lib/hv2pve-console/operator.json`. Removing it reopens first-account setup.

## Connect and discover

1. Save the workspace name, Hyper-V endpoint, Proxmox endpoint and Proxmox node.
2. Select Windows OpenSSH for a directly reachable Hyper-V host, or Proxmox guest
   agent for a nested Hyper-V VM.
3. Create the appliance's Ed25519 SSH identity. Install the displayed public key
   on the selected host accounts using their approved administrative process.
4. Scan each host key and compare its fingerprint through that host's trusted
   console. Only then confirm the fingerprint in the UI. Scanning alone never
   adds a key to `known_hosts`.
5. Test both connections. This checks SSH/guest-agent access, the selected PVE
   node and Hyper-V VMMS; the native helper can be absent at this point.
6. Run **Install source tools**. The appliance copies and hashes the maintained
   PowerShell scripts and installs the x64 helper from the latest versioned
   `Jestel2/hv2pve` GitHub release after checking GitHub's SHA256 asset digest.
   With Windows OpenSSH, the appliance downloads and verifies the binary before
   SCP transfer. With guest-agent transport, the Windows VM downloads the pinned
   release asset directly over HTTPS. The helper is self-contained; the Hyper-V
   host does not need the .NET SDK or runtime. Windows x64 and appliance HTTPS
   access to GitHub's release API are required. In guest-agent mode, the Windows
   VM also needs HTTPS access to download the release asset.
7. Run discovery. The inventory records an observation time; storage and
   bridge/network choices are populated from Proxmox.

The private SSH identity, pinned keys, connection settings, operator verifier,
inventory, migration states and durable jobs live under
`/var/lib/hv2pve-console`. The browser never receives the private key or host
credentials. The service rejects host-key mismatches and noninteractive SSH
authentication failures.

For nested Hyper-V guest-agent transport, configure the parent Proxmox VM ID and
the existing read-only artifact endpoint/manifest. The Windows guest must have
QEMU guest agent available. In either mode, Windows OpenSSH or guest-agent access
must have the required Hyper-V permissions.

## Migration workflow

Use **New migration** to select one currently observed source, its guest profile
and a unique destination VM name. The destination defaults to the source name
in Proxmox's separate VM inventory; edit it when that name already exists. Select
destination storage and test/production networks in Environment settings; those
choices apply to the configured workspace. Each new record starts at `DISCOVERED`;
it does not inherit progress from an earlier manual migration attempt.

The migration view shows eight phases: **Preflight → Baseline → Create
destination → Isolated validation → Synchronize → Cutover → Validate
destination → Rollback / finish**. The current operation, elapsed time, and
recorded source/destination state stay visible. Progress is indeterminate until
an operation finishes; there is no estimated overall percentage. Evidence,
job output, Windows preparation, and recovery details are expandable. Unrun
stages remain marked as such after an early rollback.

1. Run live preflight and capture a frozen baseline. Confirm every guest
   preparation check before creating the destination.
2. Boot on the isolated test network, verify ordinary sign-in and workload/data,
   then stop the destination and record isolated validation. The record button
   stays disabled while the clone is running; the server also checks live power
   and network state. Windows also requires a passing inspection.
3. Stop the destination and synchronize source changes. Test the latest image
   before confirming cutover readiness.
4. Choose the exact cutover scope and confirm source identity, guest/workload,
   network and recovery checks. Then separately shut down the source, capture
   and verify the final sync, connect the destination network, and start it.
5. Inspect the destination and attest sign-in, workload/data and network
   identity before recording successful cutover.
6. Either close the verified migration, or request rollback: stop the
   destination, retain its writes in a snapshot, and restore the isolated
   network. Restarting and verifying the original source are separate actions.
   Destination writes are **not reverse-synchronized**.
7. Close the record and download its JSON evidence report. Closure preserves
   VMs, disks and snapshots; it does not perform cleanup.

Cutover and rollback mutations require the exact source name. An isolated
rehearsal additionally checks both bridges and the source switch for isolation.
Production scope requires an explicitly qualified guest record; profile-seeded
guests remain unqualified. An isolated success never grants production authority.
Windows preparation can retain clone writes, restore its verified source image,
configure fixed RAM and attach an existing VirtIO ISO. The console can inspect
setup/OOBE/Audit state, identity continuity and PnP errors, and install a selected
Microsoft-signed QEMU firmware-device package from the attached CD. Source
identity comparison, ordinary sign-in and application checks remain operator
attestations. No Sysprep or Windows identity reset is performed.

## Recovery and evidence

Jobs are durable, idempotent by request ID, and serialized per migration. A
worker restart marks unfinished jobs `INTERRUPTED`. The UI blocks another
mutation until recovery is resolved. **Inspect interrupted job** reads the live
VMs and retained source receipt; resumption requires that inspection within five
minutes, the exact source name, and unchanged connection/environment settings.
For interrupted work it resumes the original saved request, reuses only hash-verified artifacts, and
consumes completed CLI receipts. Source capture tasks are not recreated.

A rejected **Record isolated validation** request is recoverable by inspection
when its owned CLI receipt proves it stopped at the running-destination
precondition before any writes. Inspection preserves the failed request, clears
only that blocker and restores access to **Stop isolated test**. It neither
stops the VM nor accepts validation. Missing/uncertain receipts and every disk
operation remain blocked. New requests check recorded and live stopped state
before submitting the CLI, so ordinary validation mistakes do not create a
recovery dead end.

A completed failed source task is not resumable. A baseline rejected solely
because application consistency was requested but the provider returned level2
has a specific acknowledgment path. Inspection must verify the owned failed
receipt, idle task, absent rejected reference point, no accepted source manifests
and no destination/disk work. Acknowledgment preserves the failed job, source
task and exports. The operator must explicitly select consistency for a separate
new capture; nothing automatically falls back to crash consistency. New attempts
use distinct directories; interrupted legacy jobs retain their original path.
A guest profile can be selected before destination creation if it was omitted
when the record was created.

Missing or failed CLI receipts, ambiguous disk writes, and interrupted snapshot
restores stay blocked for manual investigation. The UI does not offer automatic
repair or safe abandonment of every possible failure. A surviving independent
CLI worker may finish and publish its receipt; recovery does not infer success
from process submission. Transferred partial files are preserved and complete
artifacts are reused only after matching size and SHA256 checks.

A completed legacy lab rehearsal can be explicitly reconciled from its retained
matching receipt. Import checks the current disk proof, retained snapshot and
live closing state; it records the historical outcome without replaying VM
operations or granting production qualification. Exported reports contain
recorded checks and operator attestations, not a new live verification.

## Validation boundary

The console accepts **one source disk** and currently requires snapshot-capable
raw storage (RBD, ZFS or LVM-thin). NFS/directory raw storage is rejected before
allocation; a qcow2 import path is not implemented.

The normal-state Windows Server 2022 isolated rehearsal completed on
2026-12-14 with ordinary sign-in, full-disk native/final-sync verification,
isolated cutover and rollback. It used manual preparation and the lab harness,
not this new UI. Rocky/Alma and the earlier Windows Audit Mode results remain
separate scoped evidence. These results do not qualify application consistency,
Windows 11, arbitrary production roles, multi-disk or fleet migrations.

The staged UI and recovery implementation are covered by backend state-machine
and browser contract tests. They have not yet been deployed or used for a full
UI-driven disposable-host rehearsal. Deployment and that rehearsal are separate
operational gates.

The console service drains active jobs during orderly shutdown. An upgrade or
stop can therefore wait for a long-running capture or transfer to finish.
