# Migration UI preview and portability

## Running nested-lab preview

On 2026-12-12 the user authorized preview deployment on existing VM104 `hv2pve01`.
The service was verified active/enabled and HTTP 200 at `http://10.20.60.5:8090/`.
This is an intranet read-only preview, displaying the dated saved receipt. It does
not expose credentials or execute migration operations. Guest compatibility is
shown under Validation; the four requested profiles remain pending rehearsal.

Portable service installation uses the prebuilt bundle:

```bash
sudo bash install/install-ui-preview.sh
```

It installs only UI/server files under `/opt/hv2pve-ui/releases`, points `current`
at that release and enables `hv2pve-ui.service` as a sandboxed dynamic user. The
default bind is loopback. Set `HV2PVE_UI_BIND` and `HV2PVE_UI_PORT` on first
installation for environment placement. Explicit `HV2PVE_UI_DEMO_RECEIPT=1`
installs the dated lab receipt. Existing `/etc/hv2pve-ui/runtime.env` is preserved
and is authoritative on subsequent updates. It holds endpoint/receipt paths only.
Migration controller files and credentials in `/opt/hv2pve` are unchanged.

The Svelte interface is a read-only preview. It displays saved rehearsal receipts,
not live progress or executable migration controls. There is no production deployment.

## Local start

From the repository root:

```bash
cd ui
npm ci
npm run check
npm run build
cd ..
python3 controller/ui_server.py
```

Open `http://127.0.0.1:8090`. Without a receipt the interface shows environment
setup. Add `?demo=1` to explicitly explore the dated nested-lab receipt. The built
`ui/dist/index.html` is also a standalone offline demo, with no external assets.

Run `npx playwright install chromium` once, then `npm test` from `ui` for browser
checks. An existing Chromium executable can be selected with `HV2PVE_CHROMIUM`.
CI builds the preview, tests the interactions and publishes HTML/screenshots as artifacts.

To display another environment's supported verified rehearsal receipt, supply
`--receipt /path/to/sanitized-ui-receipt.json` or `HV2PVE_UI_RECEIPT`.
`ui/src/demo.json` documents the initial receipt shape. Host names, VM IDs,
networks, storage and observation time belong in that receipt, not UI components.
The initial adapter accepts only verified, source-running, non-production
rehearsals. It returns 503 for missing or unsupported evidence. It does not read
or modify migration state, refresh remote hosts, or connect to the engine.

Queue expansion, searching, filtering, detail tabs, capture selection, infrastructure
navigation and JSON receipt export work locally. Production qualification gates
remain visible. The Python server binds to loopback; remote access needs a separate
authenticated TLS deployment. No credentials belong in a browser receipt.

## Environment contract

HV2PVE targets a Linux appliance, supported Windows Hyper-V sources and Proxmox
destinations. Environment agnostic means configurable placement within that
platform contract, not support for every hypervisor or guest operating system.

The controller takes host, identity, storage and network values through CLI
arguments. `config/config.example.yaml` is a reference template; the controller
does **not** currently load it automatically. Until a unified setup flow exists,
operators must pass the matching CLI arguments and run the existing appliance,
source and isolated-network preflight checks.

Fresh environment requirements:

- Linux appliance prerequisites and sufficient staging capacity.
- Source Windows permissions and supported Hyper-V/RCT capability.
- Trusted Proxmox SSH identity and appropriate destination permissions.
- Explicit destination storage, VM allocation and isolated test network.
- Separate source production network mapping, guest conversion requirements
  and controlled cutover authorization.

Secrets stay in the environment's managed credential system. Runtime paths or
credential references are configurable; never bake passwords or private keys into
the UI, image, repository, configuration examples or receipts.

The nested lab proves one single-disk Linux workload. Application consistency,
other guests/multiple disks, unattended controller authority and locking, resumable
transport, interrupted writes, production cutover/rollback and fleet scale remain
unqualified. A portable start script is not proof of migration readiness.

## Appearance

The top-right Light/Dark switch applies to every view, including guest compatibility. It defaults to the browser system theme and stores an explicit choice under `hv2pve:theme`. Preference is applied before paint and survives reloads. The standalone preview supports the same switch. Blocked browser storage does not prevent changing the theme for the current page.

## Functional workspace

The legacy `controller/ui_server.py` can still expose local metadata and supplied
inventory without remote execution. The authenticated `controller/console_server.py`
is the separate service for live setup, discovery and owned migration jobs. See
[console setup](workspace.md) for commissioning, transport, job and deployment
details. The saved lab receipt remains separate under **View lab evidence**.

## Authenticated console

`controller/console_server.py` is the authenticated console for fresh
installations. It starts without lab inventory or default host settings. Its
first-operator setup is enabled only when the service is explicitly started with
`--commission`; the installer uses a dedicated system account and loopback-only
listener. Open it through an SSH local tunnel so the account password and session
cookie do not cross the management LAN in clear text:

```bash
ssh -L 8092:127.0.0.1:8092 OPERATOR@APPLIANCE
```

`OPERATOR` and `APPLIANCE` are placeholders, not literal account or host names.
Use the Linux SSH account assigned to you on the appliance and a key that
account accepts. If SSH reports `Permission denied (publickey)`, the tunnel has
not been established; the console remains loopback-only.

Then browse to `http://127.0.0.1:8092`. The first operator account is stored as a
salted scrypt verifier, and the one-time commissioning view closes after creation.
The console service stores its own SSH identity and known-host pins under its
private state directory. Host fingerprints must be verified from a trusted host
console before the UI accepts the pin. Private keys and host credentials are never
entered into the browser.

Build with `cd ui && npm ci && npm run check && npm run build`, then install on the
appliance with `sudo bash install/install-ui-console.sh`. This creates
`hv2pve-console.service` on port 8092 and leaves the older read-only preview on
port 8090 and the migration engine installation unchanged. The service waits for
running jobs during an orderly stop. Keep `/var/lib/hv2pve-console/operator.json`
and the rest of that state directory; deleting the operator record reopens initial
account setup.

After sign-in, configure the source and Proxmox hosts, create the appliance key,
install its public key on the selected hosts, verify and pin their fingerprints,
test access, then run discovery. Storage and network selections come from live
Proxmox discovery. Baseline, seed, sync, isolated start/stop and guest-verification
actions run as durable jobs. Production cutover is intentionally not exposed.
