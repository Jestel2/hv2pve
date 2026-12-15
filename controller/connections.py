"""Managed SSH connections and source commands for a portable appliance.

Configuration contains addresses and paths, never private key material. The
service owns its SSH identity and pinned host keys. A candidate key obtained
with ssh-keyscan is not trusted until an operator supplies its fingerprint.
All commands use argument lists and require pinned, noninteractive SSH.
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

from state import atomic_json, utc_now

DEFAULTS = dict(source_mode='ssh', hyperv_user='Administrator', proxmox_user='root',
                hyperv_port=22, proxmox_port=22, parent_vmid=0,
                source_tools='C:\\ProgramData\\HV2PVE', source_exports='C:\\HV2PVE-Exports',
                native_helper='C:\\ProgramData\\HV2PVE\\Hv2Pve.Rct.exe',
                artifact_url='', artifact_manifest='', staging_root='/var/lib/vz/hv2pve')


class Connections:
    def __init__(self, root, environment):
        self.root = Path(root)
        self.environment = environment
        self.directory = self.root / 'ssh'
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.identity = self.directory / 'identity'
        self.known_hosts = self.directory / 'known_hosts'
        self.path = self.root / 'connections.json'
        self.candidates = {}

    def settings(self):
        return {**DEFAULTS, **(json.loads(self.path.read_text()) if self.path.exists() else {})}

    def save(self, payload):
        if not isinstance(payload, dict) or set(payload) - set(DEFAULTS):
            raise ValueError('Unknown connection settings')
        values = {**DEFAULTS, **payload}
        if values['source_mode'] not in {'ssh', 'proxmox-agent'}:
            raise ValueError('Choose SSH or Proxmox guest agent source transport')
        for key in ('hyperv_user', 'proxmox_user'):
            if not isinstance(values[key], str) or not re.fullmatch(r'[A-Za-z0-9_.\\@-]{1,100}', values[key]):
                raise ValueError('Invalid SSH username')
        for key in ('hyperv_port', 'proxmox_port'):
            if type(values[key]) is not int or not 1 <= values[key] <= 65535:
                raise ValueError('Invalid SSH port')
        if type(values['parent_vmid']) is not int or not 0 <= values['parent_vmid'] <= 999999999:
            raise ValueError('Invalid parent VM ID')
        for key in ('source_tools', 'source_exports', 'native_helper', 'artifact_manifest', 'staging_root'):
            value = values[key]
            if not isinstance(value, str) or len(value) > 240 or any(c in value for c in '\r\n\x00'):
                raise ValueError('Invalid managed path')
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+', values['staging_root']) or '..' in values['staging_root'].split('/'):
            raise ValueError('Invalid destination staging directory')
        if values['artifact_url'] and not re.fullmatch(r'https?://[A-Za-z0-9.:-]+', values['artifact_url']):
            raise ValueError('Artifact endpoint must be a server origin')
        atomic_json(self.path, values)
        return self.public()

    def public(self):
        key = self.identity.with_suffix('.pub')
        return {'settings': self.settings(), 'public_key': key.read_text().strip() if key.exists() else None,
                'trusted': json.loads((self.directory/'trust.json').read_text()) if (self.directory/'trust.json').exists() else {}}

    @staticmethod
    def checked(argv, timeout=60):
        result = subprocess.run(argv, capture_output=True, timeout=timeout)
        if result.returncode:
            # Command text can contain an encoded source script. Show only the
            # bounded remote diagnostic, never render authentication arguments.
            raise RuntimeError(result.stderr.decode(errors='replace')[-2000:] or 'Remote command failed')
        return result.stdout.decode('utf-8-sig', errors='replace')

    def create_identity(self):
        if not self.identity.exists():
            self.checked(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'hv2pve-appliance', '-f', str(self.identity)])
        return self.public()

    def endpoint(self, kind):
        if kind not in {'hyperv', 'proxmox'}:
            raise ValueError('Unknown connection')
        env, config = self.environment(), self.settings()
        host = env.get(kind+'_host', '')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}', host):
            raise ValueError('Configure a valid host first')
        return host, config[kind+'_user'], config[kind+'_port']

    def scan(self, kind):
        host, _, port = self.endpoint(kind)
        text = self.checked(['ssh-keyscan', '-T', '5', '-p', str(port), '-t', 'ed25519', host], 15)
        lines = [line for line in text.splitlines() if line and not line.startswith('#')]
        if len(lines) != 1:
            raise ValueError('Host did not advertise one Ed25519 key')
        parts = lines[0].split()
        fingerprint = 'SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(parts[2])).digest()).decode().rstrip('=')
        self.candidates[kind] = (host, port, lines[0], fingerprint)
        return {'host': host, 'port': port, 'fingerprint': fingerprint,
                'note': 'Verify this fingerprint through the host console before trusting it.'}

    def trust(self, kind, fingerprint):
        host, _, port = self.endpoint(kind)
        candidate = self.candidates.get(kind)
        if not candidate or candidate[:2] != (host, port) or fingerprint != candidate[3]:
            raise ValueError('Scan this host and confirm its exact fingerprint')
        trust_file = self.directory/'trust.json'
        trust = json.loads(trust_file.read_text()) if trust_file.exists() else {}
        trust[kind] = {'host': host, 'port': port, 'fingerprint': fingerprint, 'line': candidate[2]}
        atomic_json(trust_file, trust)
        # Retain separate source/target entries; replacing either never drops
        # the other connection's trust. SSH still verifies the live presented key.
        self.known_hosts.write_text('\n'.join(sorted({v['line'] for v in trust.values()}))+'\n')
        os.chmod(self.known_hosts, 0o600)
        return self.public()

    def ssh_base(self, kind):
        host, user, port = self.endpoint(kind)
        trust = self.public()['trusted'].get(kind, {})
        if not self.identity.exists() or trust.get('host') != host or trust.get('port') != port:
            raise ValueError('Create the appliance identity and verify this host key first')
        return ['ssh', '-i', str(self.identity), '-p', str(port), '-o', 'IdentitiesOnly=yes',
                '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'UserKnownHostsFile='+str(self.known_hosts), '-o', 'ConnectTimeout=10', f'{user}@{host}']

    def pve(self, argv, timeout=60):
        return self.checked([*self.ssh_base('proxmox'), shlex.join([str(v) for v in argv])], timeout)

    @staticmethod
    def literal(value):
        return "'"+str(value).replace("'", "''")+"'"

    def powershell(self, script, timeout=600):
        # Run the caller's script in its own scope so a leading [CmdletBinding()]
        # and param(...) block remains first, as PowerShell requires. Preference
        # variables are set in the parent scope and inherited by that scriptblock.
        script = "$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Stop';& {\n"+script+"\n}"
        argv = ['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                base64.b64encode(script.encode('utf-16le')).decode()]
        config = self.settings()
        if config['source_mode'] == 'ssh':
            # EncodedCommand contains only Base64, so it does not depend on the
            # configured Windows OpenSSH default shell's quoting conventions.
            return self.checked([*self.ssh_base('hyperv'), ' '.join(argv)], timeout)
        if not config['parent_vmid']:
            raise ValueError('Select the Proxmox VM hosting nested Hyper-V')
        return self.guest_powershell(int(config['parent_vmid']), script, timeout)

    def guest_powershell(self, vmid, script, timeout=120):
        """Correlate guest-agent results without replaying commands on PID reuse.

        Windows can return an older retained exec result for a reused PID. A
        unique output marker identifies this invocation; reads may repeat, the
        submitted command must never repeat. Scriptblock keeps param() first.
        """
        import uuid
        nonce = 'HV2PVE-' + str(uuid.uuid4())
        wrapped = "$ProgressPreference='SilentlyContinue';$ErrorActionPreference='Stop';[Console]::WriteLine('" + nonce + "');& {\n" + script + "\n}"
        argv = ['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                base64.b64encode(wrapped.encode('utf-16le')).decode()]
        submitted = json.loads(self.pve(['qm', 'guest', 'exec', str(vmid), '--synchronous', '0', '--', *argv]))
        pid = submitted['pid']
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = json.loads(self.pve(['qm', 'guest', 'exec-status', str(vmid), str(pid)]))
            output = result.get('out-data', '')
            if result.get('exited') and nonce in output:
                if result.get('exitcode') != 0 or result.get('out-truncated'):
                    raise RuntimeError(result.get('err-data', 'Incomplete guest output')[-2000:])
                return output.split(nonce, 1)[1].lstrip('\r\n')
            time.sleep(1)
        raise TimeoutError('Guest command is still pending; inspect retained process ' + str(pid))

    def discover(self):
        script = (Path(__file__).resolve().parents[1]/'hyperv/scripts/export-inventory.ps1').read_text()
        source = json.loads(self.powershell(script))
        node = self.pve(['hostname', '-s']).strip()
        if node != self.environment().get('proxmox_node'):
            raise ValueError('Selected Proxmox node does not match the connected host: '+node)
        vms = json.loads(self.pve(['pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json']))
        storages = json.loads(self.pve(['pvesh', 'get', '/nodes/'+node+'/storage', '--output-format', 'json']))
        networks = json.loads(self.pve(['pvesh', 'get', '/nodes/'+node+'/network', '--output-format', 'json']))
        if not isinstance(source.get('sources'), list):
            raise ValueError('Source inventory is not a list')
        return {'observed_at': source['observed_at'], 'destination_observed_at': utc_now(),
                'sources': source['sources'], 'destinations': [{k:v.get(k) for k in ('vmid','name','node','status')} for v in vms],
                'storages': [v['storage'] for v in storages if v.get('active') and 'images' in v.get('content','')],
                'storage_details': storages, 'networks': [v['iface'] for v in networks if v.get('type') in {'bridge','OVSBridge'}],
                'node': node}
