"""Cancellation and cleanup owned by the authenticated console worker.

Cancellation is cooperative between complete operations, never a process kill.
Controls live separately from job journals so a worker cannot overwrite a stop
request. Cleanup removes only server-selected appliance paths after validating
the whole tree; metadata remains for audit/idempotency. Remote disks, VMs,
reference points, exports and shared helper downloads are never deleted here.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid

from connections import Connections
from lifecycle import Lifecycle
from state import atomic_json, utc_now


class Cancelled(Exception):
    pass


class TaskManagement:
    def __init__(self, jobs):
        self.jobs = jobs
        self.controls = jobs.workspace.root/'job-controls'
        self.archives = jobs.workspace.root/'archives'

    def identifier(self, value):
        return str(uuid.UUID(value))

    def read_job(self, identifier):
        return json.loads((self.jobs.directory/(self.identifier(identifier)+'.json')).read_text())

    def requested(self, record):
        return (self.controls/(record['id']+'.json')).exists()

    def checkpoint(self, record):
        if self.requested(record): raise Cancelled('Cancelled at an operation boundary; completed work is retained')

    def unresolved(self, records):
        # Parent recovery flags summarize children; a failed validation gate
        # after a successful child is safe to stop. Actual child uncertainty is
        # never cleared by cancellation, dismissal or cleanup.
        return any(r.get('recovery_required') and not r.get('guided') and not r.get('recovery_resolved') for r in records)

    def cancel(self, identifier):
        with self.jobs.mutex:
            record = self.read_job(identifier)
            if record.get('guided_parent'): raise ValueError('Cancel the owning guided run')
            if record.get('archived_at'): raise ValueError('This job is already archived')
            if record['status'] in {'SUCCEEDED', 'CANCELLED'}: return self.jobs.public_job(record)
            family = [record, *[r for r in self.jobs.records() if r.get('guided_parent') == record['id']]]
            if record['status'] in {'FAILED', 'INTERRUPTED'} and self.unresolved(family):
                raise ValueError('Inspect and resolve the interrupted operation before cancelling; remote work may still be running')
            atomic_json(self.controls/(record['id']+'.json'), {'requested_at': utc_now()})
            key = record.get('migration_id') or 'environment'
            if key not in self.jobs.active:
                record.update(status='CANCELLED', stage='Cancelled; completed work retained', finished_at=utc_now(), recovery_required=False)
                self.jobs.stage(record, record['stage'])
            return {**self.jobs.public_job(record), 'cancel_requested': True}

    def archive_job(self, identifier):
        with self.jobs.mutex:
            record = self.read_job(identifier)
            if record.get('migration_id'):
                raise ValueError('Use migration cleanup to archive its complete history and local files')
            if record['status'] not in {'SUCCEEDED', 'FAILED', 'CANCELLED'} or self.unresolved([record]):
                raise ValueError('Only finished jobs with no unresolved work can be cleared')
            if 'environment' in self.jobs.active: raise ValueError('Wait for the environment job to stop')
            record.setdefault('archived_at', utc_now())
            self.jobs.stage(record, record['stage'])
            return {'archived': True, 'id': record['id']}

    def owned_tree(self, path):
        """Reject symlinks, special files, hardlinks and mount boundaries.

        The complete plan is checked before any unlink. Paths are derived from
        canonical UUIDs under the service-owned workspace, never from request
        paths or source manifests. rmtree's descriptor-based implementation
        prevents symlink substitution during deletion on supported Linux.
        """
        root = self.jobs.workspace.root
        for parent in [path, *path.parents]:
            if parent == root: break
            if parent.is_symlink(): raise ValueError('Cleanup refuses linked paths')
        if not path.exists(): return []
        if not path.is_dir(): raise ValueError('Cleanup target is not an owned directory')
        device = root.stat().st_dev
        entries = []
        for current, dirs, files in os.walk(path, followlinks=False):
            for item in [Path(current), *[Path(current)/name for name in dirs+files]]:
                metadata = item.lstat()
                if metadata.st_dev != device or item.is_symlink() or os.path.ismount(item):
                    raise ValueError('Cleanup refuses symlinks and mounted folders')
                if not (stat.S_ISDIR(metadata.st_mode) or stat.S_ISREG(metadata.st_mode)):
                    raise ValueError('Cleanup refuses special files')
                if stat.S_ISREG(metadata.st_mode):
                    if metadata.st_nlink != 1: raise ValueError('Cleanup refuses shared hard-linked files')
                    entries.append((str(item.relative_to(root)), metadata.st_size, metadata.st_mtime_ns, metadata.st_blocks*512))
        return sorted(set(entries))

    def local_plan(self, migration):
        state = self.jobs.workspace.state(migration)
        records = [r for r in self.jobs.records() if r.get('migration_id') == migration]
        if self.jobs.active or any(r['status'] in {'QUEUED', 'RUNNING', 'WAITING'} for r in records):
            raise ValueError('Cancel active or waiting runs and wait for operations to finish before cleanup')
        if self.unresolved(records): raise ValueError('Resolve interrupted work before deleting recovery files')
        if state.sync.get('pending_reference_point') or state.sync.get('pending_sequence'):
            raise ValueError('Finish or recover the pending synchronization before cleanup')
        if state.phase != 'CLOSED' and (state.phase not in {'DISCOVERED', 'BASELINE_READY', 'SEEDED', 'TESTED', 'SYNCING'} or state.cutover.get('authorized')):
            raise ValueError('Finish cutover or rollback before cleanup')
        if any(r.get('guided') and r['status'] not in {'SUCCEEDED', 'CANCELLED'} for r in records):
            raise ValueError('Cancel the stopped guided run before cleanup')
        paths = [self.jobs.workspace.root/'artifacts'/migration]
        paths += [self.jobs.directory/self.identifier(r['id']) for r in records]
        entries = [item for path in paths for item in self.owned_tree(path)]
        content = {'state': json.loads((self.jobs.workspace.states/(migration+'.json')).read_text()),
                   'jobs': records, 'files': entries}
        token = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        return state, records, paths, {'migration_id': migration, 'name': state.source['vm_name'],
                'bytes': sum(item[3] for item in entries), 'files': len(entries), 'token': token,
                'folders': [str(p.relative_to(self.jobs.workspace.root)) for p in paths if p.exists()],
                'retained': 'VMs, disks, snapshots, source exports, reference points, shared downloads and audit records remain. Remote cleanup is separate.'}

    def verify_destination(self, state):
        if state.phase == 'CLOSED' or not state.destination.get('proxmox_vmid'): return
        environment = self.jobs.workspace.environment()
        if state.source.get('console_environment') and state.source['console_environment'] != environment:
            raise ValueError('Restore the migration environment before checking cleanup readiness')
        connection = Connections(self.jobs.workspace.root, lambda: environment)
        lifecycle = Lifecycle(self.jobs, connection, {}, self.jobs.workspace.states/(state.migration_id+'.json'))
        lifecycle.check_pair(source_state='Running', destination_state='stopped', bridge=state.destination['test_vnet'])

    def plan(self, migration):
        migration = self.identifier(migration)
        with self.jobs.mutex, self.jobs.workspace.locked():
            receipt=self.archives/'migrations'/migration/'cleanup.json'
            if receipt.exists(): return json.loads(receipt.read_text())
            state, _, _, plan = self.local_plan(migration)
            self.verify_destination(state)
            return plan

    def cleanup(self, migration, payload):
        migration = self.identifier(migration)
        if set(payload) != {'confirm', 'token'}: raise ValueError('Review the cleanup plan and confirm the source name')
        if not shutil.rmtree.avoids_symlink_attacks: raise ValueError('Safe directory cleanup is unavailable on this platform')
        with self.jobs.mutex, self.jobs.workspace.locked():
            archive = self.archives/'migrations'/migration
            receipt_path = archive/'cleanup.json'
            if receipt_path.exists():
                receipt = json.loads(receipt_path.read_text())
                if payload['token'] != receipt['token'] or payload['confirm'] != receipt['name']:
                    raise ValueError('Cleanup request differs from the retained operation')
                if receipt['status'] == 'SUCCEEDED': return receipt
                if self.jobs.active: raise ValueError('Wait for active jobs before resuming cleanup')
                paths = [self.jobs.workspace.root/'artifacts'/migration]
                paths += [self.jobs.directory/self.identifier(j) for j in receipt['job_ids']]
                for path in paths: self.owned_tree(path)
            else:
                state, records, paths, plan = self.local_plan(migration)
                if payload['confirm'] != plan['name'] or payload['token'] != plan['token']:
                    raise ValueError('Cleanup plan changed; review it again and confirm the exact source name')
                self.verify_destination(state)
                # Save metadata before deleting any files. Recovery retries
                # use this intent and only the same UUID-derived paths.
                archive.mkdir(parents=True, exist_ok=True, mode=0o700)
                atomic_json(archive/'report.json', self.jobs.workspace.report(migration))
                atomic_json(archive/'state.json', json.loads((self.jobs.workspace.states/(migration+'.json')).read_text()))
                receipt = {**plan, 'status': 'CLEANING', 'started_at': utc_now(), 'job_ids': [r['id'] for r in records]}
                atomic_json(receipt_path, receipt)
            # The intent blocks submission while partial cleanup retains the
            # visible record, allowing the operator to retry from the GUI.
            for path in paths:
                if path.exists(): shutil.rmtree(path)
            for identifier in receipt['job_ids']:
                record = self.read_job(identifier); record.setdefault('archived_at', utc_now())
                self.jobs.stage(record, record['stage'])
            (self.jobs.workspace.states/(migration+'.json')).unlink(missing_ok=True)
            receipt.update(status='SUCCEEDED', finished_at=utc_now())
            atomic_json(receipt_path, receipt)
            return receipt
