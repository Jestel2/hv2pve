"""Build a fork's committed source and commission a fresh Ubuntu console.

Root installs packages and service configuration. npm and dotnet execute as a
dedicated unprivileged build account against a git archive, never the operator's
untracked files. Runtime identities/accounts are created locally after install;
no source-host credentials, migration records or work disks are imported.

The web backend stays on loopback. A dedicated HTTPS nginx site admits only the
operator's chosen network. Existing unmanaged console/proxy settings cause a
refusal, rather than replacing an unrelated deployment. Reruns require the same
managed endpoint and an idle worker, retaining the operator/state and prior release.
"""
import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

ROOT = Path('/opt/hv2pve-console')
STATE = Path('/var/lib/hv2pve-console')
CONFIG = Path('/etc/hv2pve-console')
MARKER = CONFIG/'bootstrap.json'
DROPIN = Path('/etc/systemd/system/hv2pve-console.service.d/bootstrap.conf')
SITE = Path('/etc/nginx/conf.d/hv2pve-console.conf')
BUILD_USER = 'hv2pve-build'
NODE_VERSION = 'v24.24.0'  # LTS release verified 2026-12-14; installer records its digest.
PACKAGES = ['ca-certificates', 'curl', 'git', 'python3', 'rsync', 'openssh-client',
            'openssl', 'nginx', 'xz-utils', 'qemu-utils', 'qemu-guest-agent', 'dotnet-sdk-8.0']


def run(argv, **kwargs):
    return subprocess.run([str(a) for a in argv], check=True, **kwargs)


def output(argv, **kwargs):
    return run(argv, capture_output=True, text=True, **kwargs).stdout.strip()


def normalize_host(value):
    """Only a hostname or IPv4 address, never a URL or nginx/systemd fragment."""
    value = value.strip().lower()
    if not value or len(value) > 253:
        raise ValueError('Enter a DNS hostname or IPv4 address for the appliance')
    try:
        address = ipaddress.ip_address(value)
        if address.version != 4: raise ValueError('Use IPv4 or a DNS hostname for this bootstrap')
        return str(address)
    except ValueError:
        if not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in value.split('.')):
            raise ValueError('Invalid appliance hostname; do not include a scheme, port or path')
        if re.fullmatch(r'[0-9.]+', value):raise ValueError('Invalid IPv4 address')
        return value


def normalize_network(value):
    network = ipaddress.ip_network(value.strip(), strict=False)
    if network.prefixlen == 0:raise ValueError('Choose a management network rather than unrestricted access')
    return str(network)


def endpoint_config(host, network, port):
    host=normalize_host(host);network=normalize_network(network)
    if type(port) is not int or not 1024 <= port <= 65535 or port == 8092:
        raise ValueError('Choose an HTTPS port from 1024–65535 other than backend port 8092')
    return {'host':host, 'operator_network':network, 'port':port, 'origin':f'https://{host}:{port}'}


def proxy_text(config):
    return f'''# Managed by HV2PVE bootstrap; no source-host credentials here.
server {{
    listen {config['port']} ssl;
    listen [::]:{config['port']} ssl;
    server_name {config['host']};
    ssl_certificate {CONFIG}/tls/server.crt;
    ssl_certificate_key {CONFIG}/tls/server.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 32k;
    allow {config['operator_network']};
    allow 127.0.0.1;
    allow ::1;
    deny all;
    location / {{
        proxy_pass http://127.0.0.1:8092;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 60s;
    }}
}}
'''


def service_text(config):
    return f'''# Managed by HV2PVE bootstrap. HTTP is private to nginx.
[Service]
ExecStart=
ExecStart=/usr/bin/python3 /opt/hv2pve-console/current/controller/console_server.py --bind 127.0.0.1 --port 8092 --workspace-dir /var/lib/hv2pve-console --public-origin {config['origin']} --commission
'''


def write_file(path, content, mode=0o644):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    temporary=Path(name)
    try:
        with os.fdopen(fd,'w') as f:
            os.fchmod(f.fileno(),mode)
            f.write(content);f.flush();os.fsync(f.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)



def check_idle():
    active=[]
    for path in (STATE/'jobs').glob('*.json'):
        job=json.loads(path.read_text())
        if job['status'] in {'QUEUED','RUNNING'}:active.append(path.name)
    if active:raise ValueError('Wait for running/queued migration jobs before installing')


def check_existing(config):
    if MARKER.exists():
        old=json.loads(MARKER.read_text())
        if old['endpoint'] != config:
            raise ValueError('Managed endpoint differs. Preserve existing TLS/access settings; use the documented reconfiguration procedure')
    elif any(path.exists() or path.is_symlink() for path in (ROOT,STATE,CONFIG,SITE,DROPIN,DROPIN.parent.parent/'hv2pve-console.service')):
        raise ValueError('Existing unmanaged console/proxy found; bootstrap will not adopt or replace it')
    dropins=DROPIN.parent
    if any(p!=DROPIN for p in dropins.glob('*.conf')):
        raise ValueError('An additional console service override exists; inspect it before bootstrap')
    check_idle()
    if not MARKER.exists():
        for port in (8092,config['port']):
            with socket.socket() as listener:
                try:listener.bind(('0.0.0.0',port))
                except OSError as error:raise ValueError(f'Port {port} is already in use') from error


def resolve_inputs(args):
    saved=json.loads(MARKER.read_text())['endpoint'] if MARKER.exists() else {}
    host=args.hostname or saved.get('host')
    network=args.operator_network or saved.get('operator_network')
    if not host:
        if not sys.stdin.isatty():raise ValueError('Noninteractive setup requires --hostname and --operator-network')
        host=input('Appliance DNS hostname or IPv4 address: ')
    if not network:
        if not sys.stdin.isatty():raise ValueError('Noninteractive setup requires --operator-network')
        remote=os.environ.get('SSH_CONNECTION','').split()
        default=''
        if remote:
            try:default=str(ipaddress.ip_network(remote[0],strict=False))
            except ValueError:pass
        network=input(f'Browser/operator network CIDR{f" [{default}]" if default else ""}: ').strip() or default
    return endpoint_config(host,network,args.https_port or saved.get('port',8443))


def install_node(build_root):
    """Fetch an exact official Node release and verify its published SHA256."""
    name=f'node-{NODE_VERSION}-linux-x64.tar.xz'
    base=f'https://nodejs.org/dist/{NODE_VERSION}/'
    with urllib.request.urlopen(base+'SHASUMS256.txt',timeout=30) as response:
        sums=response.read().decode()
    matches=[line.split()[0] for line in sums.splitlines() if line.split()[-1]==name]
    if len(matches)!=1 or not re.fullmatch('[0-9a-f]{64}',matches[0]):raise ValueError('Missing official Node archive checksum')
    archive=build_root/name
    with urllib.request.urlopen(base+name,timeout=120) as response,archive.open('wb') as target:
        shutil.copyfileobj(response,target)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=matches[0]:raise ValueError('Node archive checksum mismatch')
    with tarfile.open(archive) as source:source.extractall(build_root,filter='data')
    return build_root/f'node-{NODE_VERSION}-linux-x64/bin',matches[0]


def prepare_tls(args, config):
    """Retain existing TLS material; generate keys locally only on first install."""
    directory=CONFIG/'tls';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    cert,key=directory/'server.crt',directory/'server.key'
    if cert.exists() or key.exists():
        if not cert.exists() or not key.exists():raise ValueError('Incomplete existing TLS pair; repair before continuing')
        if args.tls_cert or args.tls_key:raise ValueError('Existing TLS material is retained; use the documented certificate replacement procedure')
    else:
        # Stage complete material in a private directory. Failed imports never
        # leave half a pair behind, and keys are restrictive from creation.
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staged_cert=Path(temporary)/'server.crt';staged_key=Path(temporary)/'server.key'
            if args.tls_cert and args.tls_key:
                with staged_key.open('xb') as target:
                    os.chmod(staged_key,0o600)
                    with args.tls_key.open('rb') as source:shutil.copyfileobj(source,target)
                shutil.copyfile(args.tls_cert,staged_cert)
            else:
                try:ipaddress.ip_address(config['host']);kind='IP'
                except ValueError:kind='DNS'
                run(['openssl','req','-x509','-newkey','rsa:3072','-sha256','-nodes','-days','365',
                     '-keyout',staged_key,'-out',staged_cert,'-subj','/CN='+config['host'],
                     '-addext',f'subjectAltName={kind}:{config["host"]}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            validate_tls(staged_cert,staged_key,config['host'])
            staged_key.chmod(0o600);staged_cert.chmod(0o644)
            staged_key.replace(key);staged_cert.replace(cert)
    validate_tls(cert,key,config['host'])
    return cert


def validate_tls(cert,key,host):
    # Reject mismatched keys and certificates before changing any services.
    cert_public=output(['openssl','x509','-in',cert,'-pubkey','-noout'])
    key_public=output(['openssl','pkey','-in',key,'-pubout'],stdin=subprocess.DEVNULL)
    if cert_public!=key_public:raise ValueError('TLS certificate and key do not match')
    run(['openssl','x509','-in',cert,'-checkend','86400','-noout'],stdout=subprocess.DEVNULL)
    try:ipaddress.ip_address(host);check='-checkip'
    except ValueError:check='-checkhost'
    run(['openssl','x509','-in',cert,check,host,'-noout'],stdout=subprocess.DEVNULL)


def healthcheck(config,cert):
    # Verify the exact configured certificate/name through the local proxy; no
    # disabled TLS verification or dependence on external DNS propagation.
    context=ssl.create_default_context(cafile=str(cert))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    for attempt in range(20):
        try:
            with socket.create_connection(('127.0.0.1',config['port']),timeout=5) as raw:
                with context.wrap_socket(raw,server_hostname=config['host']) as stream:
                    stream.sendall(f'GET /api/session HTTP/1.0\r\nHost: {config["host"]}:{config["port"]}\r\n\r\n'.encode())
                    chunks=[]
                    while data:=stream.recv(65536):chunks.append(data)
            headers,body=b''.join(chunks).split(b'\r\n\r\n',1)
            if b' 200 ' not in headers.splitlines()[0]:raise ValueError('HTTPS session endpoint is not healthy')
            session=json.loads(body)
            if not (session.get('configured') or session.get('commissioning')):raise ValueError('Operator setup is not available')
            return session
        except (OSError,ValueError):
            if attempt==19:raise
            time.sleep(1)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hostname');parser.add_argument('--operator-network')
    parser.add_argument('--https-port',type=int)
    parser.add_argument('--tls-cert',type=Path);parser.add_argument('--tls-key',type=Path)
    args=parser.parse_args()
    if os.geteuid()!=0:raise ValueError('Run this installer with sudo')
    if platform.machine()!='x86_64':raise ValueError('The appliance bootstrap requires an amd64 VM')
    os_info=dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    if os_info.get('ID','').strip('"')!='ubuntu' or os_info.get('VERSION_ID','').strip('"')!='24.04':
        raise ValueError('Use Ubuntu Server 24.04 LTS')
    if bool(args.tls_cert)!=bool(args.tls_key):raise ValueError('Provide both --tls-cert and --tls-key, or neither')
    # Retain the process lock through installation and rollback.
    lock=open('/run/lock/hv2pve-bootstrap.lock','w')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise ValueError('Another appliance bootstrap is already running')
    config=resolve_inputs(args);check_existing(config)
    repo=Path(__file__).resolve().parents[1]
    git=['git','-c','safe.directory='+str(repo),'-C',repo]
    commit=output([*git,'rev-parse','HEAD'])
    if output([*git,'status','--porcelain','--untracked-files=no']):raise ValueError('Commit or discard tracked source changes before installing')
    if shutil.disk_usage('/var/cache').free<8*1024**3:raise ValueError('At least 8 GiB free build space is required in /var/cache')
    # Record ownership before any install mutation so an interrupted first
    # attempt can be retried without adopting an unrelated installation.
    if not MARKER.exists():
        write_file(MARKER,json.dumps({'endpoint':config,'status':'installing'})+'\n')
    print('[1/5] Installing Ubuntu packages',flush=True)
    run(['apt-get','update']);run(['apt-get','install','-y',*PACKAGES],env={**os.environ,'DEBIAN_FRONTEND':'noninteractive','NEEDRESTART_MODE':'l'})
    # A generic Linux VM/CI runner may have no virtio guest-agent channel.
    # Do not wait for a missing device; Proxmox exposes it when enabled.
    subprocess.run(['systemctl','enable','qemu-guest-agent'],check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if Path('/dev/virtio-ports/org.qemu.guest_agent.0').exists():
        subprocess.run(['systemctl','start','qemu-guest-agent'],check=False,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if subprocess.run(['id',BUILD_USER],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
        run(['useradd','--system','--create-home','--home-dir','/var/cache/hv2pve-build','--shell','/usr/sbin/nologin',BUILD_USER])
    with tempfile.TemporaryDirectory(prefix='hv2pve-build-',dir='/var/cache') as temporary:
        build=Path(temporary);build.chmod(0o755)
        archive=build/'source.tar'
        with archive.open('wb') as target:
            run([*git,'archive','HEAD','controller','hyperv','native','ui','scripts/export-guest-profiles.py','install/install-ui-console.sh'],stdout=target)
        source=build/'source';source.mkdir()
        with tarfile.open(archive) as bundle:bundle.extractall(source,filter='data')
        node,node_digest=install_node(build)
        installer=(source/'install/install-ui-console.sh').read_text()
        # .NET named mutexes and NuGet scratch files must not collide with
        # root/another user's prior SDK invocation in the shared /tmp tree.
        scratch=source/'.build-tmp';scratch.mkdir(mode=0o700)
        write_file(source/'global.json',json.dumps({'sdk':{'version':'8.0.100','rollForward':'latestFeature'}})+'\n')
        run(['chown','-R',BUILD_USER+':'+BUILD_USER,source])
        def build_command(directory,argv):
            # .NET 8 uses system-wide named-mutex files, independently of
            # TMPDIR. A transient unit gives the unprivileged builder its own
            # /tmp and /var/tmp, and kills child processes when the job exits.
            # The build tree lives in /var/cache so it remains visible inside
            # that namespace. No package hook executes with root privileges.
            run(['systemd-run','--quiet','--wait','--pipe','--collect',
                 '--property=User='+BUILD_USER,'--property=Group='+BUILD_USER,
                 '--property=PrivateTmp=yes','--property=NoNewPrivileges=yes',
                 '--property=WorkingDirectory='+str(directory),
                 'env','HOME=/var/cache/hv2pve-build','DOTNET_CLI_HOME=/var/cache/hv2pve-build',
                 f'TMPDIR={scratch}',f'PATH={node}:/usr/bin:/bin',
                 'DOTNET_CLI_TELEMETRY_OPTOUT=1','DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1',*argv])
        print('[2/5] Building the committed web UI and Windows helper',flush=True)
        build_command(source/'ui',['npm','ci'])
        build_command(source/'ui',['npm','run','check'])
        build_command(source/'ui',['npm','run','build'])
        helper=source/'controller/native-helper';helper.mkdir();run(['chown',BUILD_USER+':'+BUILD_USER,helper])
        build_command(source,['dotnet','publish','native/Hv2Pve.Rct/Hv2Pve.Rct.csproj','-c','Release','-r','win-x64',
             '--self-contained','true','-p:PublishSingleFile=true','-p:IncludeNativeLibrariesForSelfExtract=true',
             '-p:EnableCompressionInSingleFile=true','-o',helper])
        executable=helper/'Hv2Pve.Rct.exe'
        if executable.read_bytes()[:2]!=b'MZ':raise ValueError('Build did not produce a Windows helper')
        executable.rename(helper/'hv2pve-rct-win-x64.exe');executable=helper/'hv2pve-rct-win-x64.exe'
        write_file(helper/'manifest.json',json.dumps({'source_commit':commit,'sha256':hashlib.sha256(executable.read_bytes()).hexdigest(),'size':executable.stat().st_size},indent=2)+'\n')
        # Package build hooks cannot retain access to the root installation
        # script. Transient units have exited; seal the build tree.
        run(['chown','-R','root:root',source]);run(['chmod','-R','go-w',source])
        write_file(source/'install/install-ui-console.sh',installer)
        print('[3/5] Configuring HTTPS and management-network access',flush=True)
        cert=prepare_tls(args,config)
        ready=json.loads(MARKER.read_text()).get('status')=='ready'
        previous=str((ROOT/'current').resolve()) if ready and (ROOT/'current').exists() else None
        old_site=SITE.read_text() if SITE.exists() else None
        old_dropin=DROPIN.read_text() if DROPIN.exists() else None
        check_idle()
        try:
            if previous:
                run(['systemctl','stop','hv2pve-console'])
                check_idle()
            write_file(SITE,proxy_text(config));write_file(DROPIN,service_text(config))
            run(['nginx','-t'])
            print('[4/5] Installing the console service',flush=True)
            run(['bash',source/'install/install-ui-console.sh'],cwd=source)
            run(['systemctl','enable','--now','nginx']);run(['systemctl','reload','nginx'])
            print('[5/5] Verifying HTTPS and first-account setup',flush=True)
            session=healthcheck(config,cert)
        except Exception:
            for path,content in ((SITE,old_site),(DROPIN,old_dropin)):
                if content is None:path.unlink(missing_ok=True)
                else:write_file(path,content)
            if previous:
                link=ROOT/'restore-current';link.symlink_to(previous);link.replace(ROOT/'current')
                run(['systemctl','daemon-reload']);run(['systemctl','restart','hv2pve-console'])
            else:
                subprocess.run(['systemctl','disable','--now','hv2pve-console'],check=False,capture_output=True)
            subprocess.run(['systemctl','reload','nginx'],check=False,capture_output=True)
            raise
        write_file(MARKER,json.dumps({'endpoint':config,'status':'ready','source_commit':commit,'node_version':NODE_VERSION,'node_archive_sha256':node_digest,'release':str((ROOT/'current').resolve())},indent=2)+'\n')
        fingerprint=output(['openssl','x509','-in',cert,'-noout','-fingerprint','-sha256'])
        print(f'\nReady: {config["origin"]}/\nAllowed operator network: {config["operator_network"]}\nTLS {fingerprint}')
        print('Sign in with the existing operator account.' if session['configured'] else 'Open the URL and create your operator account. No default password was created.')
        print('A locally generated certificate must be trusted on your workstation, or replaced with your organization’s certificate.')


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.CalledProcessError) as error:
        print('Bootstrap stopped: '+str(error),file=sys.stderr);raise SystemExit(1)
