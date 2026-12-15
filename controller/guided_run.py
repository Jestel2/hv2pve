"""Server-owned migration sequence with durable stage identities and human gates.

Start captures the plan and downtime policy. Continue records only the checks for
the currently displayed gate. Each mechanical stage has its own ordinary job,
source-task nonce and CLI journal. Neither polling nor process startup dispatches
work. An interrupted stage can run again only through explicit inspected recovery,
where the existing receipts decide what is safe to consume or reconcile.
"""
import json
import uuid

from guests import PROFILES
from lifecycle import CUTOVER_CHECKS, VALIDATION_CHECKS
from state import atomic_json, utc_now

ACTIONS = {'start-run', 'continue-run'}
START_PHASES = {'DISCOVERED', 'BASELINE_READY', 'SEEDED', 'TESTED', 'SYNCING'}
GATE_CHECKS = {
    'isolated': {'guest-boot', 'application'},
    'readiness': CUTOVER_CHECKS,
    'downtime': {'authorize-downtime'},
    'destination': VALIDATION_CHECKS,
}


def make_plan(state, body):
    """Validate explicit start inputs and build only the remaining stages."""
    if state.phase not in START_PHASES or state.sync.get('pending_reference_point'):
        raise ValueError('Start a guided run before cutover, with no incomplete synchronization')
    if body.get('cutover_policy') not in {'automatic', 'pause'}:
        raise ValueError('Choose automatic cutover or pause before downtime')
    if body.get('scope') not in {'isolated-rehearsal', 'production'}:
        raise ValueError('Choose the migration network scope')
    if body['scope'] == 'production' and state.destination.get('guest_qualification') != 'qualified':
        raise ValueError('This guest is not production-qualified; use an isolated run')
    profile = state.source.get('guest_profile')
    if profile not in PROFILES:
        raise ValueError('Select a guest profile before starting')
    if state.phase in {'DISCOVERED', 'BASELINE_READY'}:
        if set(body.get('checks', [])) != set(PROFILES[profile].checks):
            raise ValueError('Confirm the source preparation checks before starting')
    elif body.get('checks'):
        raise ValueError('Existing destination preparation is retained; no new preparation attestation is needed')
    if state.phase == 'DISCOVERED':
        consistency = body.get('consistency')
        if consistency is None:
            consistency = 'CrashConsistent' if PROFILES[profile].family == 'linux' else 'ApplicationConsistent'
            body['consistency'] = consistency
        if consistency not in {'ApplicationConsistent', 'CrashConsistent'}:
            raise ValueError('Choose a supported capture type')
        if PROFILES[profile].family == 'linux' and consistency != 'CrashConsistent':
            raise ValueError('Linux profiles require crash-consistent capture with this Hyper-V provider')
    steps = []
    def action(name, **extra): steps.append({'action': name, **extra})
    def gate(name): steps.append({'gate': name})
    action('inspect-workflow')
    if state.phase in {'DISCOVERED', 'BASELINE_READY'}:
        action('preflight')
        if state.phase == 'DISCOVERED': action('baseline', consistency=body['consistency'])
        action('seed', checks=sorted(body['checks']))
    if state.phase in {'DISCOVERED', 'BASELINE_READY', 'SEEDED'}:
        action('test-start')
        if profile.startswith('windows'): action('inspect-guest')
        gate('isolated')
        action('test-stop')
        action('mark-tested', checks=['guest-boot', 'application'])
    if state.phase != 'SYNCING' or not state.validation.get('last_sync_verified'):
        if state.phase in {'TESTED', 'SYNCING'}: action('test-stop')
        action('sync')
    action('test-start')
    if profile.startswith('windows'): action('inspect-guest')
    gate('readiness')
    action('test-stop')
    if body['cutover_policy'] == 'pause': gate('downtime')
    action('authorize-cutover', scope=body['scope'], checks=sorted(CUTOVER_CHECKS))
    action('stop-source')
    action('final-sync')
    action('activate-destination')
    if profile.startswith('windows'): action('inspect-guest')
    gate('destination')
    action('record-cutover', checks=sorted(VALIDATION_CHECKS))
    action('close-migration')
    return {'version': 1, 'cutover_policy': body['cutover_policy'], 'scope': body['scope'],
            'source_name': state.source['vm_name'], 'source_id': state.source['vm_id'],
            'initial_phase': state.phase, 'steps': steps, 'cursor': 0, 'approvals': {}}


def fingerprint(state):
    return {'phase': state.phase, 'sequence': state.sync['sequence'],
            'reference': state.sync.get('authoritative_reference_point'),
            'destination': state.destination.get('proxmox_vmid'),
            'profile': state.source.get('guest_profile')}


def continue_run(record, body, settings, environment, state):
    """Consume exactly the current gate; old confirmations cannot approve another."""
    if record['status'] != 'WAITING' or not record.get('guided'):
        raise ValueError('This run is not waiting for confirmation')
    if record['settings'] != settings or record['environment'] != environment:
        raise ValueError('Restore the run’s original connection and environment settings')
    plan = record['guided']
    step = plan['steps'][plan['cursor']]
    gate = step.get('gate')
    if step.get('observation') != fingerprint(state):
        raise ValueError('Migration state changed since this checkpoint; inspect before continuing')
    if body.get('gate') != gate or set(body.get('checks', [])) != GATE_CHECKS.get(gate):
        raise ValueError('Confirm every check for the current run checkpoint')
    plan['approvals'][gate] = {'at': utc_now(), 'checks': sorted(body['checks'])}
    step.update(status='SUCCEEDED', finished_at=utc_now())
    plan['cursor'] += 1
    record.update(status='QUEUED', error=None, recovery_required=False)
    record.pop('finished_at', None)


def execute(jobs, record, settings, environment, key):
    """Advance the persisted cursor until a real human gate, blocker or completion.

    Child intent is saved before invocation. Parent and child share the worker's
    migration lease; a child completing never releases it. A successful child
    journal survives interruption before the parent's cursor update.
    """
    plan = record['guided']
    state = jobs.workspace.state(record['migration_id'])
    if state.source['vm_id'] != plan['source_id'] or state.source['vm_name'] != plan['source_name']:
        raise ValueError('Run source identity changed')
    linked = {step.get('job_id') for step in plan['steps']}
    if any(r.get('guided_parent') == record['id'] and r['id'] not in linked for r in jobs.records()):
        raise ValueError('Unlinked stage intent requires inspection; no new operation was dispatched')
    while plan['cursor'] < len(plan['steps']):
        jobs.management.checkpoint(record)
        step = plan['steps'][plan['cursor']]
        if 'gate' in step:
            step['observation'] = fingerprint(jobs.workspace.state(record['migration_id']))
            record.update(status='WAITING', recovery_required=False)
            jobs.stage(record, 'Waiting for '+step['gate']+' confirmation')
            return {'waiting_for': step['gate']}
        if 'job_id' not in step:
            identifier = str(uuid.uuid4())
            body = {k: v for k, v in step.items() if k in {'action', 'checks', 'scope', 'consistency'}}
            body['migration_id'] = record['migration_id']
            if body['action'] in {'authorize-cutover', 'stop-source', 'final-sync', 'activate-destination', 'record-cutover', 'close-migration'}:
                body['confirm'] = plan['source_name']
            child = {'id': identifier, 'guided_parent': record['id'], 'migration_id': record['migration_id'],
                     'action': body['action'], 'status': 'QUEUED', 'created_at': utc_now(),
                     'request': body, 'settings': settings, 'environment': environment, 'error': None}
            # Publish the child first. If interrupted before parent linkage, it
            # becomes an unresolved orphan and blocks any resumed dispatch.
            atomic_json(jobs.directory/(identifier+'.json'), child)
            step.update(job_id=identifier, status='QUEUED')
            jobs.stage(record, 'Starting '+step['action'])
        else:
            child = json.loads((jobs.directory/(step['job_id']+'.json')).read_text())
        if child['status'] != 'SUCCEEDED':
            jobs.run(child, child['request'], settings, environment, key, parent=record)
        step['status'] = child['status']
        if child['status'] != 'SUCCEEDED':
            raise RuntimeError(child.get('error') or 'Guided stage did not complete')
        if step['action'] == 'preflight' and not all(c['passed'] for c in child['result']['checks'] if c['name'] != 'Baseline'):
            raise ValueError('Preflight blocked this run: '+', '.join(c['name'] for c in child['result']['checks'] if not c['passed'] and c['name'] != 'Baseline'))
        if step['action'] == 'inspect-guest' and not child['result'].get('passed'):
            raise ValueError('Windows inspection needs attention before continuing')
        step['finished_at'] = child.get('finished_at', utc_now())
        plan['cursor'] += 1
        jobs.stage(record, 'Completed '+step['action'])
    return {'outcome': 'CLOSED', 'stages': len(plan['steps'])}
