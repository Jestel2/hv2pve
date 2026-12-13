# Private operator jobs

`controller/operator_api.py` runs actual controller CLI operations asynchronously.
It accepts an owned migration ID and a fixed action, persists job status/output,
and exposes no arbitrary commands, credentials or browser-selected paths.
The web preview does not connect to this API yet.

The listener is a Unix socket with mode600. Linux kernel peer credentials must
identify UID0. Use the existing trusted SSH administrative connection to invoke
the client on the worker host. There is no public TCP listener or browser login.
Do not make the socket publicly accessible to connect the UI; an authenticated
gateway with explicit operator authorization remains separate work.

## Temporary local Proxmox worker

Run from the repository as root on the intended Proxmox node. Replace the node
and directories with this environment's values. `--pve-local` verifies the local
host and uses installed Proxmox commands without copying an SSH key.

```bash
python3 controller/operator_api.py --socket /run/hv2pve-operator.sock serve \
  --state-root /path/to/owned-cases --layout case \
  --pve-host PROXMOX_NODE --pve-local
```

Case layout owns `STATE_ROOT/MIGRATION_ID/controller-state.json`; flat layout
owns `STATE_ROOT/MIGRATION_ID.json`. The embedded migration ID must match.
State and native inputs must already have been collected and checked by the
operator. Source discovery/capture and baseline ingestion are not API actions.

## Submit and inspect

Generate a UUID before submitting a job and retain it with the operation record.
Reuse that same request ID after an uncertain submission. The same request
returns the original job; changing its action or sequence returns a conflict.

```bash
python3 controller/operator_api.py --socket /run/hv2pve-operator.sock submit \
  --migration-id MIGRATION_ID --action status --request-id REQUEST_UUID
python3 controller/operator_api.py --socket /run/hv2pve-operator.sock get \
  --job-id RETURNED_JOB_UUID
```

Supported actions are `status`, `test-start`, `test-stop`, `ingest-sync`,
`apply-native`, `commit-sync` and `seed`. Native ingest/apply take `--sequence`
and use only the owned case's `cycleN/{delta.json,delta.bin,reference.json}`.
Commit derives the pending identity from controller state; full-disk proof is
still required by the controller. Seed requires worker environment mappings and
an operator-collected `guest-preparation.json` whose verified source GUID,
profile and completed checks match that migration. Browser selections cannot
supply preparation attestations. Production cutover/rollback are not exposed.

Jobs transition through QUEUED/RUNNING to SUCCEEDED or FAILED. SUCCEEDED requires
the real CLI's exit code0. Per-migration leases reject overlapping jobs; controller
state locks also reject concurrent mutating CLI operations. A singleton worker
lease prevents two workers from sharing the same job store. A restart marks
unfinished jobs INTERRUPTED; inspect remote state before another submission.
SIGTERM drains active operations and removes the worker's socket on clean exit.
An existing socket is rejected rather than silently replaced.

The nested lab verified actual Alma VM start/stop, idempotent status submissions,
conflicting-request rejection, singleton ownership and non-root denial. This
private Unix API remains separate from the authenticated console, which owns its
own fixed-action worker and SSH connections. Neither implementation exposes
production cutover or constitutes a production qualification.
