# Functional controller workspace

The UI can save non-secret environment settings, display observed source/destination
inventory, create real `MigrationState` records and inspect metadata/guest preflight
blockers. It reads records back from the server, including after a browser reload.
New records are `DISCOVERED`, with no baseline, destination allocation or execution.
Existing lab receipts are available separately through **View lab evidence**.

## Portable setup

Run `hyperv/scripts/export-inventory.ps1` on an authorized Hyper-V host. It only
reads VM/disk/hardware inventory. Save its JSON observation to the appliance.
Combine it with Proxmox discovery using the operator's existing trusted SSH identity:

```bash
python3 scripts/collect-inventory.py --source-json /path/to/hyperv.json \
  --pve-host PROXMOX_HOST --identity-file /path/to/managed-identity \
  --output /etc/hv2pve-ui/inventory.json
```

The console service never receives SSH keys or Windows credentials. Inventory is
an observation with its own timestamp. **Refresh data** reloads the latest observation
file and current controller records; it does not run remote discovery. Preflight
marks observations older than five minutes as blocked and does not claim to test
remote permissions, storage capacity or live host readiness.

Enable the local workspace with `HV2PVE_WORKSPACE_DIR=/var/lib/hv2pve-ui` and
`HV2PVE_INVENTORY_FILE=/etc/hv2pve-ui/inventory.json` in the service runtime config.
The installer sets systemd `StateDirectory=hv2pve-ui` for persistent local metadata.
Settings reside in `environment.json`; migration records in `migrations/<UUID>.json`.
These are the controller's actual schema, not an imitation browser queue. The
operator may inspect them using the CLI's `status --state PATH` or `validate-state`.
The UI cannot choose arbitrary filesystem paths.

Use **Environment** for host/storage/network mapping, **Infrastructure** to inspect
observed VMs, and **New migration** to select a source and optional guest profile.
**Inspect preflight** reports configuration, identity, storage, collision, baseline
and guest preparation blockers. Guest selection never attests driver preparation.

Only local metadata writes are exposed. Same-origin JSON requests are required,
unknown fields are rejected, writes are atomic and a process lock prevents duplicate
open migrations for a source. This intranet development console has no login/remote
execution authority yet. Authenticated operator sessions, owned job execution,
remote discovery, baseline capture, seed/sync/test actions and production gates
must be integrated before migration execution is exposed through the UI.
