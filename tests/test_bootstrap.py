"""Bootstrap validation without installing packages or changing host services."""
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'install'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
import bootstrap_console as bootstrap
import console_ops
from console_ops import ConsoleJobs


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        for name,relative in {'ROOT':'opt','STATE':'state','CONFIG':'etc','MARKER':'etc/bootstrap.json',
                              'SITE':'nginx/console.conf','DROPIN':'systemd/console.d/bootstrap.conf'}.items():
            patcher=patch.object(bootstrap,name,self.root/relative);patcher.start();self.addCleanup(patcher.stop)
        self.config=bootstrap.endpoint_config('console.example.org','192.0.2.14/32',8443)

    def test_config_rejects_url_injection_and_unrestricted_network(self):
        for host in ('https://host','host:8443','host;allow all','host\nx','::1','999.1.1.1','-host','host/path'):
            with self.subTest(host=host),self.assertRaises(ValueError):bootstrap.endpoint_config(host,'192.0.2.1/32',8443)
        for network in ('0.0.0.0/0','::/0','192.0.2.1;allow all'):
            with self.assertRaises(ValueError):bootstrap.endpoint_config('host',network,8443)
        for port in (0,443,8092,65536,True):
            with self.assertRaises(ValueError):bootstrap.endpoint_config('host','192.0.2.1/32',port)

    def test_proxy_preserves_origin_port_and_limits_operator_network(self):
        proxy=bootstrap.proxy_text(self.config)
        self.assertIn('proxy_set_header Host $http_host;',proxy)
        self.assertIn('allow 192.0.2.14/32;',proxy);self.assertIn('deny all;',proxy)
        self.assertIn('proxy_pass http://127.0.0.1:8092;',proxy)
        self.assertIn('--public-origin https://console.example.org:8443',bootstrap.service_text(self.config))

    def test_unmanaged_state_is_never_adopted(self):
        bootstrap.STATE.mkdir()
        with self.assertRaisesRegex(ValueError,'unmanaged'):bootstrap.check_existing(self.config)

    def test_incomplete_owned_install_can_retry_but_not_reconfigure(self):
        bootstrap.write_file(bootstrap.MARKER,json.dumps({'endpoint':self.config,'status':'installing'}))
        bootstrap.ROOT.mkdir();bootstrap.check_existing(self.config)
        with self.assertRaisesRegex(ValueError,'differs'):
            bootstrap.check_existing({**self.config,'host':'another'})

    def test_queued_or_running_migration_blocks_rerun(self):
        bootstrap.write_file(bootstrap.MARKER,json.dumps({'endpoint':self.config,'status':'ready'}))
        for status in ('QUEUED','RUNNING'):
            bootstrap.write_file(bootstrap.STATE/'jobs/a.json',json.dumps({'status':status}))
            with self.assertRaisesRegex(ValueError,'migration jobs'):bootstrap.check_existing(self.config)

    def test_port_collision_is_detected_before_install(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0));listener.listen()
            config=bootstrap.endpoint_config('localhost','127.0.0.1/32',listener.getsockname()[1])
            with self.assertRaisesRegex(ValueError,'already in use'):bootstrap.check_existing(config)

    def test_generated_tls_is_valid_and_preserved_on_rerun(self):
        args=SimpleNamespace(tls_cert=None,tls_key=None)
        config=bootstrap.endpoint_config('127.0.0.1','127.0.0.1/32',8443)
        cert=bootstrap.prepare_tls(args,config);original=cert.read_bytes()
        bootstrap.prepare_tls(args,config);self.assertEqual(original,cert.read_bytes())
        self.assertEqual((cert.parent/'server.key').stat().st_mode&0o777,0o600)
        with self.assertRaises(subprocess.CalledProcessError):
            bootstrap.validate_tls(cert,cert.parent/'server.key','wrong.example.org')

    def test_bad_tls_import_does_not_leave_partial_pair(self):
        source=self.root/'bad.crt';source.write_text('invalid')
        with self.assertRaises(subprocess.CalledProcessError):
            bootstrap.prepare_tls(SimpleNamespace(tls_cert=source,tls_key=source),self.config)
        self.assertFalse((bootstrap.CONFIG/'tls/server.key').exists())
        self.assertFalse((bootstrap.CONFIG/'tls/server.crt').exists())


class BundledHelperTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        patcher=patch.object(console_ops,'__file__',str(root/'console_ops.py'));patcher.start();self.addCleanup(patcher.stop)
        self.directory=root/'native-helper';self.directory.mkdir()
        self.exe=self.directory/ConsoleJobs.helper_asset_name
        self.exe.write_bytes(b'MZtest-bundle')
        self.metadata={'size':self.exe.stat().st_size,'sha256':hashlib.sha256(self.exe.read_bytes()).hexdigest(),'source_commit':'a'*40}
        self.manifest=self.directory/'manifest.json';self.manifest.write_text(json.dumps(self.metadata))
        self.jobs=object.__new__(ConsoleJobs)

    def test_bundle_uses_fixed_local_path_without_network(self):
        with patch('urllib.request.urlopen',side_effect=AssertionError('No GitHub dependency')):
            self.assertEqual(self.jobs.bundled_native_helper(),(self.exe,self.metadata['sha256'],self.metadata['size']))

    def test_corruption_rejected_before_any_remote_write(self):
        self.exe.write_bytes(b'MZwrong-data')
        connection=Mock()
        with self.assertRaises(ValueError):self.jobs.install_source(connection,{'id':'test'})
        connection.powershell.assert_not_called()

    def test_guest_agent_transport_rejected_before_source_changes(self):
        connection=Mock();connection.settings.return_value={'source_mode':'proxmox-agent'}
        with self.assertRaisesRegex(ValueError,'OpenSSH'):self.jobs.install_source(connection,{'id':'test'})
        connection.powershell.assert_not_called()

    def test_source_install_transfers_bundle_without_github(self):
        # Exercise the whole source preparation path with a fake remote shell.
        # All source scripts share one fixture payload, making each transfer
        # hash check meaningful without running PowerShell on a real host.
        root=self.directory.parent
        for name in ('HyperV2PVE.psm1','scripts/rct-baseline.ps1','scripts/native-sync.ps1',
                     'scripts/native-delta.ps1','scripts/console-baseline.ps1'):
            script=root/'hyperv'/name;script.parent.mkdir(parents=True,exist_ok=True)
            script.write_bytes(b'fixture-source-script')
        script_hash=hashlib.sha256(b'fixture-source-script').hexdigest()
        connection=Mock();connection.literal=lambda value:repr(value)
        connection.settings.return_value={'source_mode':'ssh','source_tools':'C:\\Tools','native_helper':'C:\\Tools\\helper.exe'}
        connection.endpoint.return_value=('windows.example.org','operator',22)
        connection.identity=root/'identity';connection.known_hosts=root/'known_hosts'

        def powershell(command):
            if 'if(Test-Path' in command:return ''
            if 'Get-FileHash' in command:
                return self.metadata['sha256'] if 'helper.exe.test.tmp' in command else script_hash
            return ''

        connection.powershell.side_effect=powershell;self.jobs.stage=Mock()
        with patch.object(self.jobs,'bundled_native_helper',return_value=(self.exe,self.metadata['sha256'],self.metadata['size'])), \
                patch('console_ops.__file__',str(root/'controller/console_ops.py')), \
                patch.object(self.jobs,'native_helper_release',side_effect=AssertionError('No release lookup')), \
                patch.object(self.jobs,'download_native_helper',side_effect=AssertionError('No download')), \
                patch.object(console_ops.Connections,'checked') as transfer:
            result=self.jobs.install_source(connection,{'id':'test'})
        self.assertTrue(result['native_helper_changed'])
        self.assertEqual(result['helper_transport'],'verified appliance SCP')
        self.assertIn(str(self.exe),transfer.call_args.args[0])

    def test_bundle_missing_manifest_never_falls_back(self):
        self.manifest.unlink()
        with self.assertRaisesRegex(ValueError,'Incomplete'):self.jobs.bundled_native_helper()

    def test_signature_length_metadata_and_symlink_rejected(self):
        for change in ({'size':1},{'sha256':'wrong'},{'source_commit':'../escape'}):
            self.manifest.write_text(json.dumps({**self.metadata,**change}))
            with self.assertRaises(ValueError):self.jobs.bundled_native_helper()
        self.exe.write_bytes(b'XXtest-bundle')
        self.manifest.write_text(json.dumps({**self.metadata,'sha256':hashlib.sha256(self.exe.read_bytes()).hexdigest()}))
        with self.assertRaisesRegex(ValueError,'Windows executable'):self.jobs.bundled_native_helper()
        self.exe.unlink();self.exe.symlink_to(self.manifest)
        with self.assertRaisesRegex(ValueError,'symlink'):self.jobs.bundled_native_helper()


if __name__=='__main__':unittest.main()
