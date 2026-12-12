#!/usr/bin/env python3
"""Combine an exported Hyper-V observation with read-only Proxmox discovery.

Run as an authorized operator with an existing pinned SSH identity. Credentials
are never copied into the inventory or the console service. Refreshing the UI
reads the resulting observation; it does not invoke this collector remotely.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from proxmox import ProxmoxSSH
from workspace import atomic_json

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--source-json", type=Path, required=True)
p.add_argument("--pve-host", required=True)
p.add_argument("--pve-user", default="root")
p.add_argument("--identity-file")
p.add_argument("--vmid", type=int, action="append", help="Optional destination inventory scope")
p.add_argument("--output", type=Path, required=True)
args = p.parse_args()
source = json.loads(args.source_json.read_text(encoding="utf-8-sig"))
if not isinstance(source.get("sources"), list) or not source.get("observed_at"):
    p.error("Source export must include an observation time and VM list")
pve = ProxmoxSSH(args.pve_host, args.pve_user, args.identity_file)
vms = pve.cluster_vms()
if args.vmid:
    vms = [vm for vm in vms if vm.get("vmid") in args.vmid]
storages = pve.command(["pvesm", "status", "--content", "images"])
payload = {"observed_at": source["observed_at"], "sources": source["sources"],
           "destination_observed_at": datetime.now(timezone.utc).isoformat(),
           "destinations": [{key: vm.get(key) for key in ("vmid", "name", "node", "status")} for vm in vms],
           "storages": [line.split()[0] for line in storages.splitlines()[1:] if len(line.split()) > 2 and line.split()[2] == "active"]}
atomic_json(args.output, payload)
print(f"Saved {len(payload['sources'])} sources and {len(vms)} destination VMs to {args.output}")
