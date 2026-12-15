"""Local console metadata, observed inventory and authoritative controller state.

This layer never invokes a shell or a hypervisor. Inventory is supplied by a
separate read-only collector. Only non-secret settings and new DISCOVERED states
are writable. A process lock prevents duplicate migrations for the same source.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import tempfile
import os
import uuid
from typing import Any

import capacity
from guests import PROFILES, guest_plan
from state import MigrationState, utc_now
from lifecycle import workflow_view

FIELDS = {"name", "description", "hyperv_host", "proxmox_host", "proxmox_node",
          "storage", "test_vnet", "production_vnet"}


class Conflict(ValueError):
    pass


def atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".workspace-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Workspace:
    def __init__(self, root: Path, inventory_file: Path | None):
        self.root = root.resolve()
        self.inventory_file = inventory_file
        self.states = self.root / "migrations"
        self.states.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def locked(self):
        with (self.root / ".workspace.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def environment(self) -> dict[str, str]:
        path = self.root / "environment.json"
        return json.loads(path.read_text()) if path.is_file() else {key: "" for key in FIELDS}

    def save_environment(self, payload: dict[str, Any]) -> dict[str, str]:
        if set(payload) - FIELDS:
            raise ValueError("Only non-secret environment fields are accepted")
        values = {key: str(payload.get(key, "")).strip() for key in FIELDS}
        for key, value in values.items():
            if len(value) > (256 if key == "description" else 100):
                raise ValueError(f"{key} is too long")
            if key not in {"name", "description"} and value and not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
                raise ValueError(f"Invalid {key}")
        if values["test_vnet"] and values["test_vnet"] == values["production_vnet"]:
            raise ValueError("Test and production networks must differ")
        with self.locked():
            atomic_json(self.root / "environment.json", values)
        return values

    def inventory(self) -> dict[str, Any]:
        if not self.inventory_file or not self.inventory_file.is_file():
            return {"observed_at": None, "sources": [], "destinations": [], "storages": [], "error": "No inventory observation configured"}
        raw = json.loads(self.inventory_file.read_text())
        if not isinstance(raw.get("sources"), list) or not isinstance(raw.get("destinations"), list):
            raise ValueError("Invalid inventory observation")
        return raw

    def state(self, migration_id: str) -> MigrationState:
        # IDs are opaque UUIDs, never user-controlled paths.
        canonical = str(uuid.UUID(migration_id))
        path = self.states / (canonical + ".json")
        if path.is_symlink():
            raise ValueError("Symlink state is not allowed")
        return MigrationState.load(path)

    def all_states(self) -> list[MigrationState]:
        result = []
        for path in sorted(self.states.glob("*.json")):
            if path.is_symlink():
                continue
            result.append(self.state(path.stem))
        return result

    @staticmethod
    def public_state(state: MigrationState) -> dict[str, Any]:
        # Deliberately exclude raw history details, paths and any future secrets.
        return {"id": state.migration_id, "phase": state.phase, "workflow": workflow_view(state),
                "source_id": state.source.get("vm_id"), "name": state.source.get("vm_name"),
                "host": state.source.get("computer_name"), "guest_profile": state.source.get("guest_profile"),
                "generation": state.source.get("generation"), "processor_count": state.source.get("processor_count"),
                "memory_startup_bytes": state.source.get("memory_startup_bytes"),
                "disk_count": len(state.source.get("disks") or []),
                "destination_name": state.destination.get("name") or state.source.get("vm_name"),
                "destination_vmid": state.destination.get("proxmox_vmid"),
                "destination_node": state.destination.get("proxmox_node"),
                "updated_at": state.updated_at_utc,
                "validation": {key: state.validation.get(key, False) for key in
                               ("baseline_verified", "isolated_boot_verified", "last_sync_verified", "application_verified")},
                "history": [{"at": event.get("at_utc"), "event": event.get("event")} for event in state.history]}

    def overview(self) -> dict[str, Any]:
        return {"environment": self.environment(), "inventory": self.inventory(),
                "migrations": [self.with_rehearsal(s) for s in self.all_states()],
                "execution_enabled": False, "read_at": utc_now()}

    def report(self, migration_id):
        """Export recorded evidence without credentials or arbitrary file reads."""
        state=self.state(migration_id)
        return {'report_version':1, 'exported_at':utc_now(), 'migration':self.public_state(state),
                'disk_verification':{key:{field:proof.get(field) for field in
                    ('sequence','reference_point','metadata_sha256','full_sha256')}
                    for key,proof in state.sync.get('disks',{}).items()},
                'note':'Recorded proof and operator attestations. Exporting does not perform a live verification or grant production qualification.'}

    def with_rehearsal(self, state):
        value=self.public_state(state)
        value['storage']=capacity.estimate(self.root,state,'baseline' if state.phase=='DISCOVERED' else 'sync')
        # Discovery is metadata only. Import still checks exact disk proof,
        # retained snapshots and live closing state under operator confirmation.
        available=False
        for path in (self.root/'rehearsals').glob('*/normal-rehearsal-completion.json'):
            if path.is_symlink():continue
            try:
                receipt=json.loads(path.read_text())
                available |= receipt.get('migration_id')==state.migration_id and receipt.get('status')=='PASSED'
            except (ValueError,OSError):continue
        value['workflow']['legacy_rehearsal_available']=available and not state.cutover.get('completion')
        return value

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        if set(payload) - {"source_id", "guest_profile", "destination_name"}:
            raise ValueError("Unexpected migration fields")
        profile = payload.get("guest_profile") or None
        if profile is not None and profile not in PROFILES:
            raise ValueError("Unknown guest profile")
        with self.locked():
            inventory = self.inventory()
            candidates = [s for s in inventory["sources"] if s.get("id") == payload.get("source_id")]
            if len(candidates) != 1:
                raise ValueError("Select exactly one observed source VM")
            source = candidates[0]
            # Keep the source identity as the destination default: this is a
            # one-VM-to-one-VM migration, and Proxmox has its own VM namespace.
            default_name = str(source.get("name") or f"hv2pve-{str(source['id'])[:8]}")
            destination_name = str(payload.get("destination_name") or default_name).strip()
            if len(destination_name) > 100 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", destination_name):
                raise ValueError("Destination name must be 1-100 letters, digits, dots, underscores or hyphens and start with a letter or digit")
            if any(vm.get("name") == destination_name for vm in inventory["destinations"]):
                raise Conflict(f"Destination name {destination_name!r} already exists")
            for existing in self.all_states():
                if existing.source.get("vm_id") == source["id"] and existing.source.get("computer_name") == source["host"] and existing.phase != "CLOSED":
                    raise Conflict("A migration already exists for this source VM")
            state = MigrationState(str(uuid.uuid4()))
            state.destination["name"] = destination_name
            state.source = {"vm_id": source["id"], "vm_name": source["name"], "computer_name": source["host"],
                            "generation": source.get("generation"), "processor_count": source.get("processor_count"),
                            "memory_startup_bytes": source.get("memory_startup_bytes"), "disks": source.get("disks", []),
                            "guest_profile": profile, "inventory_observed_at": inventory.get("observed_at")}
            state.set_phase("DISCOVERED", reason="Operator selected observed source inventory")
            state.record_event("migration_created_from_inventory")
            state.save(self.states / (state.migration_id + ".json"))
            return self.public_state(state)

    def preflight(self, migration_id: str) -> dict[str, Any]:
        state = self.state(migration_id)
        environment = self.environment()
        inventory = self.inventory()
        checks = []
        def check(name: str, passed: bool, detail: str):
            checks.append({"name": name, "passed": passed, "detail": detail})
        required = ("hyperv_host", "proxmox_host", "proxmox_node", "storage", "test_vnet", "production_vnet")
        check("Environment", all(environment.get(k) for k in required), "Configure source, destination, storage and both networks")
        check("Network isolation", bool(environment.get("test_vnet")) and bool(environment.get("production_vnet")) and environment["test_vnet"] != environment["production_vnet"], "Both test and production networks must be configured and differ")
        check("Source identity", any(s.get("id") == state.source.get("vm_id") and s.get("host") == state.source.get("computer_name") for s in inventory["sources"]), "Source must remain in the observed inventory")
        try:
            observed = datetime.fromisoformat(inventory.get("observed_at") or "")
            age = (datetime.now(timezone.utc) - observed).total_seconds()
            fresh = 0 <= age <= 300
        except (ValueError, TypeError):
            fresh = False
        check("Inventory freshness", fresh, "Observation must be no more than five minutes old; refresh the collector before execution")
        check("Disk inventory", bool(state.source.get("disks")), "At least one source disk is required")
        destination_name = state.destination.get("name") or str(state.source.get("vm_name") or "")
        same_name = [vm for vm in inventory["destinations"] if vm.get("name") == destination_name]
        allocated_vmid = state.destination.get("proxmox_vmid")
        if allocated_vmid is None:
            destination_name_ok = not same_name
            destination_name_detail = f"Destination name {destination_name!r} must be unique in the observed Proxmox inventory"
        else:
            destination_name_ok = any(int(vm.get("vmid", -1)) == int(allocated_vmid) for vm in same_name)
            destination_name_detail = f"Allocated destination VM {allocated_vmid} must retain the selected name {destination_name!r}"
        check("Destination name", destination_name_ok, destination_name_detail)
        check("Storage", environment.get("storage") in inventory.get("storages", []), "Destination storage must be observed")
        space=capacity.estimate(self.root,state,"baseline" if state.phase=="DISCOVERED" else "sync")
        check("Appliance staging space",space["passed"],space["detail"])
        check("Baseline", bool(state.validation.get("baseline_verified")), "A verified baseline is required before seeding")
        profile = state.source.get("guest_profile")
        preparation = guest_plan(profile, state.source) if profile else None
        return {"migration_id": state.migration_id, "phase": state.phase, "checked_at": utc_now(),
                "inventory_observed_at": inventory.get("observed_at"), "checks": checks,
                "guest_preparation": preparation, "execution_enabled": False,
                "note": "Metadata preflight only. Local staging capacity is checked; remote permissions, remote capacity and live host readiness are not checked."}
