import base64
from functools import partial
from http.server import ThreadingHTTPServer
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'controller'))
from connections import Connections
from console_auth import ConsoleAuth
from console_ops import ConsoleJobs
from console_server import ConsoleHandler
from workspace import Workspace


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_account_persists_only_verifier_and_sessions_expire_on_restart(self):
        auth=ConsoleAuth(self.root,True)
        token=auth.login({'username':'operator','password':'fixture-password-123'},'test')
        self.assertNotIn('fixture-password-123',auth.path.read_text())
        self.assertTrue(auth.authenticated('hv2pve_session='+token))
        self.assertFalse(ConsoleAuth(self.root).authenticated('hv2pve_session='+token))
        with self.assertRaises(PermissionError):auth.login({'username':'operator','password':'wrong-fixture-password'},'test')
        self.assertFalse(auth.status()['commissioning'])

    def test_commissioning_is_explicit_and_failed_attempts_are_bounded(self):
        auth=ConsoleAuth(self.root)
        with self.assertRaises(PermissionError):auth.login({'username':'operator','password':'fixture-password-123'},'test')
        auth=ConsoleAuth(self.root,True)
        auth.login({'username':'operator','password':'fixture-password-123'},'test')
        for _ in range(10):
            with self.assertRaises(PermissionError):auth.login({'username':'operator','password':'wrong-fixture-password'},'bad')
        with self.assertRaisesRegex(PermissionError,'Too many'):auth.login({'username':'operator','password':'fixture-password-123'},'bad')

    def test_host_key_requires_matching_scanned_endpoint_and_fingerprint(self):
        environment={'proxmox_host':'target'}
        connection=Connections(self.root,lambda:environment)
        line='target ssh-ed25519 '+base64.b64encode(b'public-fixture-key').decode()
        with patch.object(connection,'checked',return_value=line):candidate=connection.scan('proxmox')
        with self.assertRaises(ValueError):connection.trust('proxmox','wrong')
        environment['proxmox_host']='other'
        with self.assertRaises(ValueError):connection.trust('proxmox',candidate['fingerprint'])
        environment['proxmox_host']='target';connection.trust('proxmox',candidate['fingerprint'])
        connection.identity.touch()
        argv=connection.ssh_base('proxmox')
        self.assertIn('StrictHostKeyChecking=yes',argv);self.assertIn('BatchMode=yes',argv)
        self.assertIn('IdentitiesOnly=yes',argv)

    def test_connection_config_rejects_credentials_ports_and_command_fragments(self):
        connection=Connections(self.root,lambda:{})
        for payload in [{'password':'fixture'},{'hyperv_port':True},{'hyperv_user':'user;command'}, {'staging_root':'/safe/../other'}]:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):connection.save(payload)

    def test_native_helper_release_requires_canonical_asset_and_digest(self):
        jobs=object.__new__(ConsoleJobs)
        digest=hashlib.sha256(b'MZfixture').hexdigest()
        release={'assets':[{'name':'hv2pve-rct-win-x64.exe','digest':'sha256:'+digest,'size':9,
                'browser_download_url':'https://github.com/Jestel2/hv2pve/releases/download/v0.1.0/hv2pve-rct-win-x64.exe'}]}
        jobs.helper_release_api='https://api.github.com/repos/Jestel2/hv2pve/releases/latest'
        jobs.helper_asset_name='hv2pve-rct-win-x64.exe'
        with patch('console_ops.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(release).encode())):
            url,expected,size=jobs.native_helper_release()
        self.assertEqual(url,release['assets'][0]['browser_download_url'])
        self.assertEqual((expected,size),(digest,9))
        release['assets'][0]['browser_download_url']='https://example.invalid/helper.exe'
        with patch('console_ops.urllib.request.urlopen',return_value=io.BytesIO(json.dumps(release).encode())):
            with self.assertRaisesRegex(RuntimeError,'outside the canonical repository'):
                jobs.native_helper_release()

    def test_native_helper_download_verifies_size_signature_and_digest(self):
        jobs=object.__new__(ConsoleJobs);jobs.workspace=SimpleNamespace(root=self.root)
        jobs.helper_asset_name='hv2pve-rct-win-x64.exe'
        payload=b'MZfixture-native-helper'
        digest=hashlib.sha256(payload).hexdigest()
        url='https://github.com/Jestel2/hv2pve/releases/download/v0.1.0/hv2pve-rct-win-x64.exe'
        with patch('console_ops.urllib.request.urlopen',return_value=io.BytesIO(payload)):
            cached=jobs.download_native_helper(url,digest,len(payload))
        self.assertEqual(cached.read_bytes(),payload)
        with patch('console_ops.urllib.request.urlopen',return_value=io.BytesIO(payload)):
            self.assertEqual(jobs.download_native_helper(url,digest,len(payload)),cached)
        invalid=b'not-an-executable';invalid_hash=hashlib.sha256(invalid).hexdigest()
        with patch('console_ops.urllib.request.urlopen',return_value=io.BytesIO(invalid)):
            with self.assertRaisesRegex(ValueError,'size or executable signature'):
                jobs.download_native_helper(url,invalid_hash,len(invalid))

    def test_http_authentication_origin_and_real_failed_job_are_durable(self):
        workspace=Workspace(self.root/'workspace',self.root/'inventory.json')
        jobs=ConsoleJobs(workspace);self.addCleanup(jobs.close)
        auth=ConsoleAuth(workspace.root,True)
        server=ThreadingHTTPServer(('127.0.0.1',0),partial(ConsoleHandler,directory=str(self.root),receipt=None,
                workspace=workspace,origins=set(),auth=auth,jobs=jobs,secure_cookie=False))
        origin='http://127.0.0.1:'+str(server.server_port)
        server.RequestHandlerClass=partial(ConsoleHandler,directory=str(self.root),receipt=None,workspace=workspace,
                origins={origin},auth=auth,jobs=jobs,secure_cookie=False)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def request(path,payload=None,cookie='',request_origin=origin):
            headers={'Content-Type':'application/json','Origin':request_origin,'Cookie':cookie}
            req=urllib.request.Request(origin+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
            try:
                with urllib.request.urlopen(req) as response:return response.status,json.load(response),response.headers
            except urllib.error.HTTPError as response:return response.code,json.load(response),response.headers
        self.assertEqual(request('/api/workspace')[0],401)
        report_path='/api/migrations/'+str(uuid.uuid4())+'/report'
        self.assertEqual(request(report_path)[0],401)
        self.assertEqual(request('/api/login',{'username':'operator','password':'fixture-password-123'},request_origin='http://wrong')[0],403)
        status,_,headers=request('/api/login',{'username':'operator','password':'fixture-password-123'})
        self.assertEqual(status,200);cookie=headers['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('SameSite=Strict',headers['Set-Cookie'])
        with patch.object(workspace,'report',return_value={'report_version':1}) as report:
            self.assertEqual(request(report_path,cookie=cookie)[:2],(200,{'report_version':1}))
            report.assert_called_once_with(report_path.split('/')[3])
        self.assertEqual(request('/api/environment',{'name':'Fresh','proxmox_host':'target'},cookie)[0],200)
        payload={'action':'test-connections','request_id':str(uuid.uuid4())}
        status,job,_=request('/api/jobs',payload,cookie);self.assertEqual(status,202)
        for _ in range(100):
            stored=jobs.list()[0]
            if stored['status']=='FAILED':break
            time.sleep(.01)
        self.assertEqual(stored['status'],'FAILED');self.assertIn('identity',stored['error'])
        self.assertEqual(request('/api/jobs',payload,cookie)[1]['id'],job['id'])
        self.assertEqual(request('/api/jobs',{**payload,'action':'discover'},cookie)[0],400)
        self.assertEqual(request('/api/jobs',{'action':'shell','request_id':str(uuid.uuid4())},cookie)[0],400)
        request('/api/logout',{},cookie);self.assertEqual(request('/api/workspace',cookie=cookie)[0],401)
