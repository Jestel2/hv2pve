"""Explicit, evidence-gated console migration stages.

Lifecycle owns observations and operator checkpoints; the maintained controller
owns disk capture/application and phase validation. Every remote mutation is
scoped to the saved source GUID and destination disk map. Source and destination
are never started together on the cutover network. Rehearsal authorization is
separate from production qualification. No credentials or arbitrary commands
are accepted from the browser.
"""
import hashlib
import json
from pathlib import Path
import re
from datetime import datetime, timezone

from proxmox import ProxmoxSSH
from safety import SafetyError, require_cutover_ready, require_isolated_test
from state import MigrationState, migration_lock, atomic_json, utc_now

ACTIONS = {'inspect-workflow', 'inspect-guest', 'prepare-windows-hardware',
           'install-windows-driver', 'authorize-cutover', 'stop-source',
           'activate-destination', 'record-cutover', 'begin-rollback',
           'restart-source', 'record-rollback', 'close-migration', 'import-rehearsal'}
CONFIRMED = ACTIONS - {'inspect-workflow', 'inspect-guest'}
CUTOVER_CHECKS = {'source-normal', 'destination-signin', 'workload', 'network', 'recovery'}
VALIDATION_CHECKS = {'signin', 'workload', 'network'}


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(4194304):
            digest.update(block)
    return digest.hexdigest()


class Lifecycle:
    def __init__(self, jobs, connection, record, state_path):
        self.jobs, self.connection, self.record = jobs, connection, record
        self.path = Path(state_path)

    def state(self):
        return MigrationState.load(self.path)

    def save(self, callback):
        """Mutate only current metadata under the shared controller lock."""
        with migration_lock(self.path):
            state = self.state()
            callback(state)
            state.save(self.path)
        return state

    def pve(self):
        c = self.connection
        host, user, port = c.endpoint('proxmox')
        c.ssh_base('proxmox')
        return ProxmoxSSH(host, user, str(c.identity), known_hosts_file=str(c.known_hosts), port=port)

    def source(self):
        """Read one exact VM; include networking proof for isolated rehearsals."""
        s, q = self.state(), self.connection.literal
        script = "$v=Get-VM -Id " + q(s.source['vm_id']) + ";if($v.Name -ne " + q(s.source['vm_name']) + "){throw 'Source identity changed'};"
        script += "$nets=@(Get-VMNetworkAdapter -VM $v|ForEach-Object {$n=$_;$sw=Get-VMSwitch -Name $n.SwitchName;$a=@(Get-NetAdapter|Where-Object {$_.InterfaceDescription -eq $sw.NetAdapterInterfaceDescription});@{mac=$n.MacAddress;switch=$n.SwitchName;type=$sw.SwitchType.ToString();uplink_macs=@($a|ForEach-Object {$_.MacAddress})}});"
        script += "@{id=$v.Id.ToString();name=$v.Name;state=$v.State.ToString();networks=$nets;forwarding=@(Get-NetIPInterface|ForEach-Object {$_.Forwarding.ToString()})}|ConvertTo-Json -Depth 6 -Compress"
        value = json.loads(self.connection.powershell(script))
        if value['id'].lower() != s.source['vm_id'].lower() or value['name'] != s.source['vm_name']:
            raise ValueError('Source identity changed')
        return value

    def destination(self):
        s, pve = self.state(), self.pve()
        vmid = int(s.destination['proxmox_vmid'])
        if self.connection.pve(['hostname', '-s']).strip() != self.connection.environment()['proxmox_node']:
            raise ValueError('Connected destination node changed')
        cfg = pve.config(vmid)
        if cfg.get('name') != (s.destination.get('name') or s.source['vm_name']):
            raise ValueError('Destination name or VM identity changed')
        for disk in s.destination['disk_map'].values():
            if cfg.get(disk['slot'], '').split(',')[0] != disk['volume']:
                raise ValueError('Destination disk ownership changed')
        nets = [key for key in cfg if re.fullmatch(r'net\d+', key)]
        if nets != ['net0']:
            raise ValueError('Exactly one mapped destination network is required')
        bridge = next((x[7:] for x in cfg['net0'].split(',') if x.startswith('bridge=')), None)
        return {'vmid': vmid, 'status': pve.status(vmid), 'bridge': bridge, 'config': cfg}

    def isolation(self, source):
        """Prove both rehearsal bridges and the source switch are isolated.

        An External Hyper-V switch is accepted only with a managed nested parent
        whose matching uplink NIC is on the selected isolated source bridge.
        Otherwise use a Private/Internal switch with forwarding disabled.
        """
        s = self.state()
        bridges = [s.destination['test_vnet'], s.destination['production_vnet']]
        if not all(bridges) or bridges[0] == bridges[1]:
            raise ValueError('Distinct isolated validation networks are required')
        for bridge in bridges:
            links = json.loads(self.connection.pve(['ip', '-j', 'link', 'show', 'master', bridge]))
            if any(not x['ifname'].startswith(('tap', 'fwpr', 'fwln')) for x in links):
                raise ValueError('Isolated validation bridge has an unverified uplink: ' + bridge)
            addrs = json.loads(self.connection.pve(['ip', '-j', 'addr', 'show', 'dev', bridge]))
            if len(addrs) != 1 or any(a.get('scope') != 'link' for a in addrs[0]['addr_info']):
                raise ValueError('Isolated validation bridge has routed addressing: ' + bridge)
        if Path('/proc/sys/net/ipv4/ip_forward').read_text().strip() != '0':
            raise ValueError('Disable appliance forwarding before an isolated rehearsal')
        if not source['forwarding'] or any(v not in ('Disabled', '0') for v in source['forwarding']):
            raise ValueError('Source host forwarding must be disabled for rehearsal')
        if len(source['networks']) != 1:
            raise ValueError('One source NIC is required for this rehearsal')
        network = source['networks'][0]
        if network['type'] not in {'Private', 'Internal'}:
            settings = self.connection.settings()
            if settings['source_mode'] != 'proxmox-agent' or not settings['parent_vmid']:
                raise ValueError('Cannot prove External source switch isolation on this host')
            parent = self.pve().config(int(settings['parent_vmid']))
            macs = {re.sub('[^0-9A-F]', '', x.upper()) for x in network['uplink_macs']}
            matches = [v for k, v in parent.items() if re.fullmatch(r'net\d+', k)
                       and re.sub('[^0-9A-F]', '', v.split(',')[0].split('=')[-1].upper()) in macs]
            if len(matches) != 1 or 'bridge=' + bridges[1] not in matches[0].split(','):
                raise ValueError('Nested source switch does not map to the isolated cutover bridge')

    def check_pair(self, source_state=None, destination_state=None, bridge=None):
        src, dst = self.source(), self.destination()
        if source_state and src['state'] != source_state:
            raise ValueError('Source must be ' + source_state + '; observed ' + src['state'])
        if destination_state and dst['status'] != destination_state:
            raise ValueError('Destination must be ' + destination_state + '; observed ' + dst['status'])
        if bridge and dst['bridge'] != bridge:
            raise ValueError('Destination network differs from the expected stage')
        if self.state().cutover.get('scope') == 'isolated-rehearsal':
            self.isolation(src)
        return src, dst

    def confirmed(self, body):
        if body.get('confirm') != self.state().source['vm_name']:
            raise ValueError('Type the exact source VM name to confirm this stage')

    def checkpoint(self, name, details=None):
        def update(s):
            s.cutover.setdefault('checkpoints', {})[name] = {'at': utc_now(), **(details or {})}
            s.record_event('console_checkpoint', checkpoint=name, **(details or {}))
        return self.save(update)

    def effect(self, name, operation, verify, *, reconcile=True):
        """Journal an external effect before submission; reconcile on resume.

        A started effect is never replayed. Its live postcondition can establish
        completion, otherwise the operator sees an explicit recovery blocker.
        """
        effects = self.record.setdefault('effects', {})
        old = effects.get(name)
        if old:
            if old['status'] == 'SUCCEEDED':
                return
            if reconcile and verify():
                effects[name] = {'status': 'SUCCEEDED', 'at': utc_now()}
                self.jobs.stage(self.record, name)
                return
            raise ValueError('Uncertain step: ' + name + '. Inspect live state; it will not be replayed.')
        effects[name] = {'status': 'STARTED', 'at': utc_now()}
        self.jobs.stage(self.record, name)
        operation()
        if not verify():
            raise ValueError('Postcondition failed: ' + name)
        effects[name] = {'status': 'SUCCEEDED', 'at': utc_now()}
        self.jobs.stage(self.record, name)

    def windows(self):
        s = self.state()
        return (s.source.get('guest_profile') or '').startswith('windows')

    def inspect_guest(self):
        """Read Windows setup, identity and PnP state through the guest agent."""
        dst = self.destination()
        if dst['status'] != 'running':
            raise ValueError('Start the destination before inspecting Windows')
        if not self.windows():
            raise ValueError('Automated guest inspection is currently for Windows profiles')
        script = (Path(__file__).resolve().parents[1]/'hyperv/scripts/inspect-windows-guest.ps1').read_text()
        proof = json.loads(self.connection.guest_powershell(dst['vmid'], script))
        proof.update(observed_at=utc_now(), sequence=self.state().sync['sequence'])
        proof['passed'] = proof['setup'] == 0 and proof['oobe'] == 0 and proof['audit'] == 0 and not proof['device_errors']
        previous = self.state().destination.get('windows_identity')
        if previous and proof['machine_guid'] != previous:
            proof['passed'] = False
            proof['identity_error'] = 'Windows identity differs from the first inspected clone'
        def update(state):
            state.destination['guest_inspection'] = proof
            state.destination.setdefault('windows_identity', proof['machine_guid'])
            state.record_event('windows_guest_inspected', passed=proof['passed'], sequence=proof['sequence'])
        self.save(update)
        return proof

    def require_guest(self):
        if self.windows():
            p = self.state().destination.get('guest_inspection') or {}
            if not p.get('passed') or p.get('sequence') != self.state().sync['sequence']:
                raise ValueError('Inspect Windows after the latest sync and resolve setup/driver errors')

    def execute(self, action, body):
        s = self.state()
        if action in CONFIRMED:
            self.confirmed(body)
        if action == 'inspect-workflow':
            src = self.source()
            dst = self.destination() if s.destination.get('proxmox_vmid') else None
            value = {'source': src, 'destination': {k: v for k, v in dst.items() if k != 'config'} if dst else None, 'observed_at': utc_now()}
            self.checkpoint('live-inspection', value)
            return value
        if action == 'inspect-guest':
            return self.inspect_guest()
        if action == 'authorize-cutover':
            if s.phase not in {'TESTED', 'SYNCING', 'CUTOVER_READY'} or s.sync.get('pending_reference_point'):
                raise ValueError('Finish isolated verification and synchronization first')
            if set(body.get('checks', [])) != CUTOVER_CHECKS:
                raise ValueError('Confirm source setup, destination sign-in, workload, network and recovery checks')
            self.require_guest()
            src, dst = self.check_pair(destination_state='stopped', bridge=s.destination['test_vnet'])
            if src['state'] not in {'Running', 'Off'}:
                raise ValueError('Source must be running or already safely off before cutover')
            scope = body.get('scope')
            if scope not in {'production', 'isolated-rehearsal'}:
                raise ValueError('Choose the exact cutover scope')
            if scope == 'production':
                require_cutover_ready(s)
                if s.destination.get('guest_qualification') != 'qualified':
                    raise SafetyError('Production requires an explicitly qualified guest record')
            else:
                require_isolated_test(s)
                if not s.validation['last_sync_verified'] or not s.sync['authoritative_reference_point']:
                    raise ValueError('A verified incremental sync is required')
                self.isolation(src)
            def authorize(state):
                state.cutover.update(scope=scope, authorized=True, authorized_at_utc=utc_now())
                state.set_phase('CUTOVER_READY', reason='All cutover checks confirmed')
                state.set_phase('CUTOVER_IN_PROGRESS', reason='Operator authorized ' + scope)
                state.record_event('console_cutover_authorized', scope=scope, checks=sorted(CUTOVER_CHECKS))
            self.save(authorize)
            return self.checkpoint('cutover-authorized', {'scope': scope}).cutover
        if action == 'stop-source':
            if s.phase != 'CUTOVER_IN_PROGRESS' or not s.cutover['authorized'] or s.cutover.get('destination_writes_possible'):
                raise ValueError('Source shutdown requires a newly authorized cutover')
            src, _ = self.check_pair(destination_state='stopped', bridge=s.destination['test_vnet'])
            if src['state'] not in {'Running', 'Off'}:
                raise ValueError('Source is neither running nor safely stopped')
            q = self.connection.literal
            script = '$v=Get-VM -Id ' + q(s.source['vm_id']) + ';if($v.Name -ne ' + q(s.source['vm_name']) + "){throw 'Source identity changed'};if($v.State.ToString() -eq 'Running'){Stop-VM -VM $v -Confirm:$false};if((Get-VM -Id $v.Id).State.ToString() -ne 'Off'){throw 'Graceful shutdown did not complete'}"
            self.jobs.source_task(self.connection, self.record, script, self.connection.settings()['source_exports'] + '\\jobs')
            self.check_pair('Off', 'stopped', s.destination['test_vnet'])
            self.jobs.cli('mark-source-stopped', '--state', self.path, '--confirm', s.source['vm_name'])
            return self.checkpoint('source-off').cutover
        if action == 'activate-destination':
            if s.phase != 'CUTOVER_IN_PROGRESS' or not s.cutover['authorized'] or not s.cutover.get('final_sync_completed_at_utc') or s.sync.get('pending_reference_point') or not s.validation['last_sync_verified']:
                raise ValueError('Verified source-off final sync is required')
            src, dst = self.check_pair('Off')
            target = s.destination['production_vnet']
            if s.cutover.get('scope', 'production') == 'production' and s.destination.get('guest_qualification') != 'qualified':
                raise ValueError('This guest profile is not production-qualified')
            if not self.record.get('effects') and dst['status'] != 'stopped':
                raise ValueError('Destination must be stopped before activation')
            pve, vmid = self.pve(), dst['vmid']
            self.effect('Connect cutover network', lambda: pve.set_network(vmid, 'net0', pve.with_bridge(dst['config']['net0'], target)), lambda: self.destination()['bridge'] == target)
            self.check_pair('Off', bridge=target)
            self.save(lambda state: state.cutover.update(destination_writes_possible=True))
            self.effect('Start destination', lambda: pve.start(vmid), lambda: self.destination()['status'] == 'running')
            def activated(state):
                state.destination['powered_on'] = True
                state.cutover['destination_started_at_utc'] = utc_now()
                state.destination.pop('guest_inspection', None)
            self.save(activated)
            return self.checkpoint('destination-started', {'network': target}).cutover
        if action == 'record-cutover':
            if s.phase != 'CUTOVER_IN_PROGRESS' or not s.cutover.get('destination_started_at_utc'):
                raise ValueError('Activate and verify the destination first')
            if set(body.get('checks', [])) != VALIDATION_CHECKS:
                raise ValueError('Verify ordinary sign-in, workload/data and network identity')
            self.check_pair('Off', 'running', s.destination['production_vnet'])
            self.require_guest()
            self.jobs.cli('mark-cutover-complete', '--state', self.path, '--network-verified', '--guest-verified', '--application-verified')
            return self.checkpoint('cutover-verified', {'operator_checks': sorted(VALIDATION_CHECKS)}).cutover
        if action == 'begin-rollback':
            if s.phase not in {'CUTOVER_IN_PROGRESS', 'CUTOVER_COMPLETE', 'ROLLBACK_IN_PROGRESS'} or not s.cutover['authorized']:
                raise ValueError('Rollback requires an authorized cutover')
            if body.get('checks') != ['retain-destination-writes']:
                raise ValueError('Acknowledge that destination writes are retained, not reverse-synchronized')
            _, dst = self.check_pair('Off')
            pve, vmid = self.pve(), dst['vmid']
            self.effect('Stop destination', lambda: pve.stop(vmid), lambda: self.destination()['status'] == 'stopped')
            self.check_pair('Off', 'stopped')
            snapshot = 'hv2pve-rollback-' + self.record['id'][:8]
            def snapshot_present():
                return self.has_snapshot(vmid, snapshot)
            self.effect('Retain destination writes', lambda: pve.snapshot(vmid, snapshot), snapshot_present)
            if not snapshot_present():
                raise ValueError('Retained destination snapshot is no longer available')
            self.effect('Restore isolated network', lambda: pve.set_network(vmid, 'net0', pve.with_bridge(dst['config']['net0'], s.destination['test_vnet'])), lambda: self.destination()['bridge'] == s.destination['test_vnet'])
            self.check_pair('Off', 'stopped', s.destination['test_vnet'])
            def stopped(state):
                state.destination['powered_on'] = False
                state.cutover['retained_snapshot'] = snapshot
                state.set_phase('ROLLBACK_IN_PROGRESS', reason='Destination writes retained; destination stopped and isolated')
            self.save(stopped)
            return self.checkpoint('rollback-destination-safe', {'snapshot': snapshot}).cutover
        if action == 'restart-source':
            if s.phase != 'ROLLBACK_IN_PROGRESS' or not s.cutover.get('retained_snapshot'):
                raise ValueError('Retain and isolate the destination before restarting the source')
            self.check_pair(destination_state='stopped', bridge=s.destination['test_vnet'])
            if not self.has_snapshot(s.destination['proxmox_vmid'], s.cutover['retained_snapshot']):
                raise ValueError('Retained destination snapshot is missing; source restart blocked')
            q = self.connection.literal
            script = '$v=Get-VM -Id ' + q(s.source['vm_id']) + ';if($v.Name -ne ' + q(s.source['vm_name']) + "){throw 'Source identity changed'};if($v.State.ToString() -eq 'Off'){Start-VM -VM $v};if((Get-VM -Id $v.Id).State.ToString() -ne 'Running'){throw 'Source startup did not complete'}"
            self.jobs.source_task(self.connection, self.record, script, self.connection.settings()['source_exports'] + '\\jobs')
            self.check_pair('Running', 'stopped', s.destination['test_vnet'])
            self.save(lambda state: state.source.update(state='Running'))
            return self.checkpoint('source-restarted').cutover
        if action == 'record-rollback':
            if s.phase != 'ROLLBACK_IN_PROGRESS' or not s.cutover.get('checkpoints', {}).get('source-restarted'):
                raise ValueError('Restart and verify the original source first')
            if set(body.get('checks', [])) != VALIDATION_CHECKS:
                raise ValueError('Confirm source sign-in, workload/data and network identity')
            self.check_pair('Running', 'stopped', s.destination['test_vnet'])
            self.jobs.cli('mark-rolled-back', '--state', self.path, '--confirm', s.source['vm_name'])
            self.checkpoint('rollback-verified', {'operator_checks': sorted(VALIDATION_CHECKS), 'reverse_synchronization': False})
            return self.complete('ROLLED_BACK')
        if action == 'close-migration':
            if s.phase not in {'CUTOVER_COMPLETE', 'ROLLED_BACK'}:
                raise ValueError('Verify cutover or rollback before closing')
            if s.phase == 'CUTOVER_COMPLETE':
                self.check_pair('Off', 'running', s.destination['production_vnet'])
            else:
                self.check_pair('Running', 'stopped', s.destination['test_vnet'])
            result = self.complete(s.phase)
            self.save(lambda state: state.set_phase('CLOSED', reason='Operator closed the verified workflow; retained disks and snapshots unchanged'))
            return result
        if action == 'prepare-windows-hardware':
            return self.prepare_windows(body)
        if action == 'install-windows-driver':
            return self.install_driver(body)
        if action == 'import-rehearsal':
            return self.import_rehearsal()
        raise ValueError('Unsupported lifecycle action')

    def complete(self, outcome):
        s = self.state()
        result = {'outcome': outcome, 'scope': s.cutover.get('scope', 'production'),
                  'completed_at': utc_now(), 'sequence': s.sync['sequence'],
                  'retained_snapshot': s.cutover.get('retained_snapshot'),
                  'checkpoints': s.cutover.get('checkpoints', {}),
                  'production_qualified': s.destination.get('guest_qualification') == 'qualified'}
        self.save(lambda state: state.cutover.update(completion=result))
        atomic_json(self.jobs.workspace.root/'artifacts'/s.migration_id/'completion.json', result)
        return result

    def prepare_windows(self, body):
        s = self.state()
        if not self.windows() or s.phase not in {'SEEDED', 'TESTED', 'SYNCING'}:
            raise ValueError('Windows preparation belongs to the isolated testing phase')
        iso = body.get('driver_iso', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+:iso/[A-Za-z0-9_.-]+\.iso', iso):
            raise ValueError('Select an existing Proxmox VirtIO ISO volume')
        _, dst = self.check_pair(destination_state='stopped', bridge=s.destination['test_vnet'])
        pve, vmid = self.pve(), dst['vmid']
        saved = self.record.setdefault('windows_input', {'snapshot': s.destination.get('pristine_snapshot'), 'iso': iso})
        self.jobs.stage(self.record, 'Checking Windows preparation inputs')
        if saved['iso'] != iso:
            raise ValueError('Driver media differs from the retained preparation job')
        snapshot = saved['snapshot']
        if not snapshot or s.destination.get('pristine_reference_point') != s.sync['authoritative_reference_point']:
            raise ValueError('A source-matching pristine snapshot is required')
        storage = iso.split(':')[0]
        volumes = json.loads(self.connection.pve(['pvesm', 'list', storage, '--content', 'iso', '--output-format', 'json']))
        if not any(v['volid'] == iso for v in volumes):
            raise ValueError('Driver ISO is not present on the selected storage')
        retained = 'hv2pve-prep-' + self.record['id'][:8]
        self.effect('Retain pre-preparation writes', lambda: pve.snapshot(vmid, retained), lambda: self.has_snapshot(vmid, retained))
        # Restoring the verified base discards only the clone's current working
        # view, now retained above. Never use boot-modified blocks as sync base.
        # A snapshot parent label does not prove that an interrupted disk
        # restore finished. Only this invocation's successful command return
        # can establish completion; an ambiguous restore needs manual recovery.
        self.effect('Restore source-matching disk', lambda: pve.restore_snapshot(vmid, snapshot), lambda: self.pve().config(vmid).get('parent') == snapshot, reconcile=False)
        clean = 'hv2pve-hardware-' + self.record['id'][:8]
        self.effect('Configure fixed RAM and driver media', lambda: self.connection.pve(['qm', 'set', str(vmid), '--balloon', '0', '--ide2', iso + ',media=cdrom']), lambda: self.pve().config(vmid).get('balloon') == '0' and self.pve().config(vmid).get('ide2', '').split(',')[0] == iso)
        self.effect('Retain prepared pristine snapshot', lambda: pve.snapshot(vmid, clean), lambda: self.has_snapshot(vmid, clean))
        def prepared(state):
            state.destination.update(pristine_snapshot=clean, driver_iso=iso)
            state.destination.pop('guest_inspection', None)
        self.save(prepared)
        return {'snapshot': clean, 'retained_writes': retained, 'driver_iso': iso, 'next': 'Start isolated test, inspect Windows, then install the signed driver if required.'}

    def has_snapshot(self, vmid, name):
        node = self.connection.environment()['proxmox_node']
        snapshots = json.loads(self.connection.pve(['pvesh', 'get', '/nodes/'+node+'/qemu/'+str(vmid)+'/snapshot', '--output-format', 'json']))
        return any(x['name'] == name and not x.get('snapstate') for x in snapshots) and not self.pve().config(vmid).get('lock')

    def install_driver(self, body):
        s = self.state()
        if not self.windows() or s.phase not in {'SEEDED', 'TESTED', 'SYNCING', 'CUTOVER_IN_PROGRESS'}:
            raise ValueError('Driver preparation requires a Windows validation phase')
        _, dst = self.check_pair(destination_state='running')
        if s.phase == 'CUTOVER_IN_PROGRESS':
            self.check_pair('Off', 'running', s.destination['production_vnet'])
        elif dst['bridge'] != s.destination['test_vnet']:
            raise ValueError('Prepare drivers only on the isolated clone')
        digest = body.get('catalog_sha256', '')
        if not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('Select a catalog from the current Windows inspection')
        proof = self.inspect_guest()
        choices = [d for d in proof['drivers'] if d['sha256'] == digest and d['valid'] and 'Microsoft' in (d.get('publisher') or '')]
        if len(choices) != 1:
            raise ValueError('Expected one valid Microsoft-signed catalog from the attached driver CD')
        catalog = choices[0]['catalog']
        if not re.fullmatch(r'[A-Za-z]:\\qemufwcfg\\[A-Za-z0-9_-]+\\amd64\\qemufwcfg\.cat', catalog):
            raise ValueError('Select the matching amd64 QEMU firmware-device package')
        q = self.connection.literal
        script = '$cat=' + q(catalog) + ';if((Get-FileHash $cat).Hash.ToLowerInvariant() -ne ' + q(digest) + "){throw 'Catalog changed'};if((Get-AuthenticodeSignature $cat).Status.ToString() -ne 'Valid'){throw 'Invalid catalog signature'};$inf=[IO.Path]::ChangeExtension($cat,'inf');pnputil.exe /add-driver $inf /install|Out-Null;if($LASTEXITCODE -notin @(0,3010)){throw 'Signed driver installation failed'}"
        # pnputil independently validates package/catalog binding. The caller
        # cannot select an arbitrary script, unsigned INF or filesystem path.
        self.effect('Install signed firmware-device driver', lambda: self.connection.guest_powershell(dst['vmid'], script), lambda: self.inspect_guest()['passed'])
        return self.inspect_guest()

    def import_rehearsal(self):
        """Reconcile a retained lab receipt without executing a migration.

        This imports historical evidence with explicit operator confirmation and
        fresh closing-state checks. It never confers production qualification.
        """
        s = self.state()
        if s.phase not in {'TESTED', 'SYNCING'} or s.sync.get('pending_reference_point'):
            raise ValueError('Only a settled legacy rehearsal can be reconciled')
        self.check_pair('Running', 'stopped', s.destination['test_vnet'])
        candidates = []
        for path in (self.jobs.workspace.root/'rehearsals').glob('*/normal-rehearsal-completion.json'):
            if path.is_symlink():
                continue
            value = json.loads(path.read_text())
            if value.get('migration_id') == s.migration_id and value.get('status') == 'PASSED':
                candidates.append((path, value))
        if len(candidates) != 1:
            raise ValueError('No unique retained completed rehearsal receipt for this migration')
        path, value = candidates[0]
        if value.get('production_authorized') is not False or not value.get('source_desktop_confirmation', {}).get('operator_confirmed_ordinary_signin'):
            raise ValueError('Receipt lacks scoped rollback sign-in evidence')
        disk = s.sync.get('disks', {}).get('0', {})
        if disk.get('full_sha256') != value.get('final_full_sha256'):
            raise ValueError('Receipt does not match the latest verified destination disk')
        retained = value.get('closing_state', {}).get('retained_post_cutover_writes')
        if not retained or not self.has_snapshot(s.destination['proxmox_vmid'], retained):
            raise ValueError('Retained post-cutover snapshot is missing')
        def reconciled(state):
            state.cutover.update(scope='isolated-rehearsal', retained_snapshot=retained,
                                 imported_receipt_sha256=file_hash(path))
            state.set_phase('ROLLED_BACK', force=True, reason='Operator reconciled retained isolated rehearsal evidence and live closing state')
            state.record_event('legacy_rehearsal_imported', sha256=file_hash(path), production_authorized=False)
        self.save(reconciled)
        return self.complete('ROLLED_BACK')


def workflow_view(state):
    """Present recorded facts, never infer remote completion from a job launch."""
    c, d, v = state.cutover, state.destination, state.validation
    checkpoint = c.get('checkpoints', {})
    phase = state.phase
    completion = c.get('completion')
    steps = [
        ('preflight', 'Preflight', bool(checkpoint.get('preflight', {}).get('passed'))),
        ('baseline', 'Baseline', bool(v.get('baseline_verified'))),
        ('seed', 'Create destination', bool(d.get('proxmox_vmid'))),
        ('test', 'Isolated validation', bool(d.get('tested'))),
        ('sync', 'Synchronize', bool(v.get('last_sync_verified'))),
        ('cutover', 'Cutover', bool(c.get('destination_started_at_utc'))),
        ('validate', 'Validate destination', bool(checkpoint.get('cutover-verified')) or phase == 'CUTOVER_COMPLETE'),
        ('rollback', 'Rollback / finish', bool(checkpoint.get('rollback-verified')) or phase in {'ROLLED_BACK','CLOSED'}),
    ]
    current = {'BASELINE_READY':'seed', 'SEEDED':'test', 'TESTED':'sync',
               'SYNCING':'sync', 'CUTOVER_READY':'cutover',
               'CUTOVER_IN_PROGRESS':'validate' if c.get('destination_started_at_utc') else 'cutover',
               'CUTOVER_COMPLETE':'rollback', 'ROLLBACK_IN_PROGRESS':'rollback'}.get(phase)
    if phase == 'DISCOVERED':
        current = 'baseline' if steps[0][2] else 'preflight'
    result = [{'id': key, 'label': label, 'status': 'complete' if passed else ('current' if key == current else 'pending')}
              for key, label, passed in steps]
    if phase in {'ROLLED_BACK', 'CLOSED'}:
        # A partial cutover may be rolled back before activation/validation.
        # Do not paint skipped stages as successful just because it is closed.
        result = [{**step, 'status': step['status'] if step['status']=='complete' else 'not-run'} for step in result]
    titles = {'DISCOVERED':'Capture a verified baseline', 'BASELINE_READY':'Create the isolated destination',
              'SEEDED':'Verify the isolated guest', 'TESTED':'Synchronize source changes',
              'SYNCING':'Validate the latest sync and prepare cutover', 'CUTOVER_READY':'Authorize cutover',
              'CUTOVER_IN_PROGRESS':'Cutover in progress', 'CUTOVER_COMPLETE':'Destination validated',
              'ROLLBACK_IN_PROGRESS':'Restore the original source', 'ROLLED_BACK':'Rollback verified',
              'CLOSED':'Migration closed'}
    if phase == 'CUTOVER_IN_PROGRESS':
        if c.get('destination_started_at_utc'): title='Verify the destination after cutover'
        elif c.get('final_sync_completed_at_utc'): title='Activate the destination'
        elif c.get('source_stopped_at_utc'): title='Run the final synchronization'
        else: title='Shut down the source'
    else: title=titles.get(phase, phase.replace('_',' ').title())
    return {'title':title, 'steps':result, 'scope':c.get('scope'),
            'source_state':state.source.get('state','Unknown'), 'destination_powered_on':d.get('powered_on'),
            'test_network':d.get('test_vnet'), 'cutover_network':d.get('production_vnet'),
            'source_stopped_at':c.get('source_stopped_at_utc'), 'final_sync_at':c.get('final_sync_completed_at_utc'),
            'destination_started_at':c.get('destination_started_at_utc'), 'checkpoints':checkpoint,
            'sequence':state.sync.get('sequence',0), 'pending_sync':bool(state.sync.get('pending_reference_point')),
            'guest_inspection':d.get('guest_inspection'), 'driver_iso':d.get('driver_iso'),
            'production_qualified':d.get('guest_qualification')=='qualified', 'completion':completion,
            'retained_snapshot':c.get('retained_snapshot')}
