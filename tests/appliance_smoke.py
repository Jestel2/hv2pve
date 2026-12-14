"""Disposable CI appliance only: commission, rerun, and verify retained state.

Never run on an existing operator appliance. No source/destination is contacted.
The ephemeral fixture password exists only in this process and HTTPS requests.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys


def main():
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise SystemExit('This destructive fixture is restricted to disposable GitHub Actions runners')
    config=json.loads(Path('/etc/hv2pve-console/bootstrap.json').read_text())
    assert config['status']=='ready'
    origin='https://localhost:8443'
    cert=Path('/etc/hv2pve-console/tls/server.crt')
    original_cert=cert.read_bytes()
    context=ssl.create_default_context(cafile=str(cert))

    def request(method,path,payload=None,cookie=None):
        connection=http.client.HTTPSConnection('localhost',8443,context=context,timeout=20)
        headers={'Origin':origin,'Content-Type':'application/json'}
        if cookie:headers['Cookie']=cookie
        connection.request(method,path,json.dumps(payload) if payload is not None else None,headers)
        response=connection.getresponse();data=response.read();header=dict(response.getheaders())
        connection.close()
        return response.status,header,data

    status,_,data=request('GET','/api/session')
    assert status==200 and json.loads(data)['commissioning']
    assert not Path('/var/lib/hv2pve-console/operator.json').exists()
    status,_,data=request('GET','/')
    assert status==200 and b'<html' in data
    status,_,_=request('GET','/api/workspace');assert status==401
    credentials={'username':'ci-operator','password':secrets.token_urlsafe(32)}
    status,headers,data=request('POST','/api/login',credentials);assert status==200
    cookie=headers['Set-Cookie']
    assert all(flag in cookie for flag in ('Secure','HttpOnly','SameSite=Strict'))
    cookie=cookie.split(';',1)[0]
    status,_,data=request('GET','/api/workspace',cookie=cookie)
    workspace=json.loads(data);assert status==200
    assert not workspace['migrations'] and not workspace['jobs']
    assert not any(workspace['environment'].values())
    assert not workspace['inventory']['sources'] and not workspace['inventory']['destinations']
    assert workspace['connections']['public_key'] is None
    source_commit=subprocess.check_output(['git','-c','safe.directory='+str(Path.cwd()),'rev-parse','HEAD'],text=True).strip()
    manifest=json.loads(Path('/opt/hv2pve-console/current/controller/native-helper/manifest.json').read_text())
    assert manifest['source_commit']==source_commit==config['source_commit']
    helper=Path('/opt/hv2pve-console/current/controller/native-helper/hv2pve-rct-win-x64.exe')
    assert hashlib.sha256(helper.read_bytes()).hexdigest()==manifest['sha256']
    # Persist a non-secret setting through a full second bootstrap. Account
    # continuity is proved by logging in, without reading its verifier file.
    status,_,_=request('POST','/api/environment',{'name':'CI retained fixture'},cookie)
    assert status==200
    subprocess.run(['sudo','bash','install/bootstrap-console.sh'],check=True)
    assert cert.read_bytes()==original_cert
    status,_,data=request('GET','/api/session');assert not json.loads(data)['commissioning']
    status,_,_=request('GET','/api/workspace',cookie=cookie);assert status==401
    status,headers,_=request('POST','/api/login',credentials);assert status==200
    status,_,data=request('GET','/api/workspace',cookie=headers['Set-Cookie'].split(';',1)[0])
    assert status==200 and json.loads(data)['environment']['name']=='CI retained fixture'
    print('PASS: HTTPS, first account, secure session, empty appliance, commit-matched helper, rerun and retained account/settings/TLS')


if __name__=='__main__':main()
