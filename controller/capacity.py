"""Conservative local staging estimates, independent of remote storage capacity.

Logical disk sizes bound worst-case full delta payloads. Already retained files
consume the observed free space; they are never treated as reclaimable here.
Checks run again before capture and each transfer, since free space can change.
"""
import shutil

GIB = 1024**3
RECOMMENDED = 512 * GIB


def disk_bytes(state):
    sizes = [d.get('VirtualSizeBytes', d.get('virtual_size_bytes')) for d in state.source.get('disks', [])]
    if not sizes or any(type(n) is not int or n <= 0 for n in sizes):
        raise ValueError('Refresh source discovery to obtain every disk’s logical size')
    return sum(sizes)


def appliance(root):
    usage = shutil.disk_usage(root)
    return {'total_bytes': usage.total, 'free_bytes': usage.free,
            'used_bytes': usage.used, 'recommended_bytes': RECOMMENDED}


def estimate(root, state, action='baseline', reserved=0):
    usage = appliance(root)
    try:
        logical = disk_bytes(state)
    except ValueError as error:
        return {**usage, 'passed': False, 'required_bytes': None, 'detail': str(error)}
    # New captures need a baseline and room for two worst-case deltas. Later
    # syncs need one additional full delta. Include metadata/headroom in both.
    copies = 3 if action in {'baseline', 'start-run'} else 1
    required = logical * copies + (logical + 9)//10 + 8*GIB
    available = max(0, usage['free_bytes'] - reserved)
    return {**usage, 'logical_bytes': logical, 'required_bytes': required,
            'reserved_bytes': reserved, 'available_bytes': available,
            'passed': available >= required,
            'detail': f'{required/GIB:.1f} GiB required; {available/GIB:.1f} GiB available. '
                      + ('Includes baseline and two worst-case deltas.' if copies == 3 else 'Includes one worst-case delta.')}


def require(root, state, action, reserved=0):
    value = estimate(root, state, action, reserved)
    if not value['passed']: raise ValueError('Appliance staging space: '+value['detail'])
    return value['required_bytes']


def require_transfer(root, length):
    if type(length) is not int or length <= 0: raise ValueError('Invalid transfer length')
    if shutil.disk_usage(root).free < length + 2*GIB:
        raise ValueError('Not enough appliance space for this transfer plus 2 GiB reserve; clean up old migrations or expand staging storage')
