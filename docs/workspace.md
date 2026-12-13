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

Use **New migration** to select one currently observed source and its guest
profile. Each new record starts at `DISCOVERED`; it does not inherit progress from
an earlier manual rehearsal. Run live preflight, capture the baseline, confirm
the guest-specific preparation checks, seed the isolated Proxmox destination,
boot and inspect it, then run incremental syncs from the UI. Jobs are durable,
idempotent by request ID, serialized per migration, and shown with stage and
result. A worker restart marks unfinished jobs `INTERRUPTED`; inspect both hosts
before submitting a retry.

This console currently accepts one source disk per migration. Production
cutover and rollback are not exposed in the UI. The current audit-mode Windows
Server rehearsal and the Rocky/AlmaLinux results qualify specific isolated lab
mechanics; they do not qualify normal Windows sign-in, application consistency,
fleet scale or production cutover.

The console service drains active jobs during orderly shutdown. An upgrade or
stop can therefore wait for a long-running capture or transfer to finish.
