#!/usr/bin/env python3
"""Authenticated portable console, separate from the legacy receipt preview.

The service owns its workspace, SSH identity, sessions and job worker. A fresh
installation has no inventory or lab defaults. Explicit commissioning enables
first-operator setup once. HTTPS is required for remote production use; the
insecure-lab flag is an explicit development exception, never an automatic
fallback. All mutations require an authenticated same-origin JSON request.
"""
import argparse
import capacity
from functools import partial
from http.server import ThreadingHTTPServer
import json
import re
from pathlib import Path
import signal
import threading
from urllib.parse import urlsplit

from console_auth import ConsoleAuth
from console_ops import ConsoleJobs
from ui_server import Handler
from workspace import Workspace


class ConsoleHandler(Handler):
    def __init__(self,*args,auth,jobs,secure_cookie=True,**kwargs):
        self.auth=auth;self.jobs=jobs;self.secure_cookie=secure_cookie
        super().__init__(*args,**kwargs)

    def json_response(self,payload,status=200,cookie=None):
        body=json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        if cookie is not None:
            self.send_header('Set-Cookie',cookie+'; Path=/; HttpOnly; SameSite=Strict'+('; Secure' if self.secure_cookie else ''))
        self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def authorized(self):
        if not self.auth.authenticated(self.headers.get('Cookie','')):
            self.json_response({'error':'Operator login required'},401);return False
        return True

    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/api/session':return self.json_response({**self.auth.status(),'authenticated':self.auth.authenticated(self.headers.get('Cookie',''))})
        if path.startswith('/api/') and not self.authorized():return
        try:
            if path=='/api/workspace':
                return self.json_response({**self.workspace.overview(),'execution_enabled':True,
                                          'connections':self.jobs.connections.public(),'jobs':self.jobs.list(),'console':True,
                                          'appliance_storage':capacity.appliance(self.workspace.root)})
            if path=='/api/jobs':return self.json_response(self.jobs.list())
            cleanup=re.fullmatch(r'/api/migrations/([a-f0-9-]+)/cleanup-plan',path)
            if cleanup:return self.json_response(self.jobs.management.plan(cleanup.group(1)))
            report=re.fullmatch(r'/api/migrations/([a-f0-9-]+)/report',path)
            if report:return self.json_response(self.workspace.report(report.group(1)))
            return super().do_GET()
        except (ValueError,OSError,RuntimeError) as error:return self.json_response({'error':str(error)},400)

    def do_POST(self):
        path=urlsplit(self.path).path
        if not path.startswith('/api/'):return self.send_error(404)
        origin=self.headers.get('Origin','')
        if origin not in self.origins or self.headers.get('Host')!=urlsplit(origin).netloc:
            return self.json_response({'error':'Same-origin request required'},403)
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=32768 or self.headers.get_content_type()!='application/json':raise ValueError('Bounded JSON body required')
            payload=json.loads(self.rfile.read(length))
            if not isinstance(payload,dict):raise ValueError('Expected an object')
            if path=='/api/login':
                token=self.auth.login(payload,self.client_address[0])
                return self.json_response({'authenticated':True},cookie='hv2pve_session='+token)
            if not self.authorized():return
            control=re.fullmatch(r'/api/jobs/([a-f0-9-]+)/(cancel|archive)',path)
            if control:
                if payload!={'confirm':True}:raise ValueError('Confirm the task action')
                method=self.jobs.management.cancel if control.group(2)=='cancel' else self.jobs.management.archive_job
                return self.json_response(method(control.group(1)))
            cleanup=re.fullmatch(r'/api/migrations/([a-f0-9-]+)/cleanup',path)
            if cleanup:return self.json_response(self.jobs.management.cleanup(cleanup.group(1),payload))
            if path=='/api/logout':
                self.auth.logout(self.headers.get('Cookie',''));return self.json_response({'authenticated':False},cookie='hv2pve_session=; Max-Age=0')
            if path in {'/api/environment','/api/connections','/api/connections/identity','/api/connections/scan','/api/connections/trust'} and self.jobs.active:
                raise ValueError('Wait for active jobs before changing connection configuration')
            if path=='/api/environment':return self.json_response(self.workspace.save_environment(payload))
            if path=='/api/connections':return self.json_response(self.jobs.connections.save(payload))
            if path=='/api/connections/identity':
                if payload:raise ValueError('Identity creation accepts no parameters')
                return self.json_response(self.jobs.connections.create_identity())
            if path=='/api/connections/scan':
                if set(payload)!={'kind'}:raise ValueError('Select one connection')
                return self.json_response(self.jobs.connections.scan(payload['kind']))
            if path=='/api/connections/trust':
                if set(payload)!={'kind','fingerprint'}:raise ValueError('Confirm connection and fingerprint')
                return self.json_response(self.jobs.connections.trust(payload['kind'],payload['fingerprint']))
            if path=='/api/jobs':return self.json_response(self.jobs.submit(payload),202)
            if path=='/api/migrations':
                result=self.workspace.create(payload)
                state=self.workspace.state(result['id']);state.source['console_environment']=self.workspace.environment()
                state.save(self.workspace.states/(result['id']+'.json'))
                return self.json_response(result,201)
            return self.json_response({'error':'Unknown route'},404)
        except PermissionError as error:return self.json_response({'error':str(error)},403)
        except (ValueError,TypeError,KeyError) as error:return self.json_response({'error':str(error)},400)
        except (OSError,RuntimeError) as error:return self.json_response({'error':str(error)},503)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind',default='127.0.0.1');parser.add_argument('--port',type=int,default=8090)
    parser.add_argument('--workspace-dir',type=Path,required=True)
    parser.add_argument('--public-origin',required=True)
    parser.add_argument('--static-dir',type=Path,default=Path(__file__).resolve().parents[1]/'ui/dist')
    parser.add_argument('--commission',action='store_true')
    parser.add_argument('--allow-insecure-lab',action='store_true')
    args=parser.parse_args()
    if not (args.static_dir/'index.html').is_file():parser.error('Build the UI first')
    origin=urlsplit(args.public_origin)
    if origin.scheme not in {'http','https'} or not origin.netloc or origin.path not in {'','/'}:parser.error('Public origin must be a server origin')
    if origin.scheme!='https' and origin.hostname not in {'localhost','127.0.0.1','::1'} and not args.allow_insecure_lab:
        parser.error('Use HTTPS for a remote console; HTTP requires explicit insecure-lab mode')
    workspace=Workspace(args.workspace_dir,args.workspace_dir/'inventory.json')
    jobs=ConsoleJobs(workspace);auth=ConsoleAuth(workspace.root,args.commission)
    handler=partial(ConsoleHandler,directory=str(args.static_dir),receipt=None,workspace=workspace,
                    origins={args.public_origin.rstrip('/')},auth=auth,jobs=jobs,secure_cookie=origin.scheme=='https')
    server=ThreadingHTTPServer((args.bind,args.port),handler)
    print('Console listening at '+args.public_origin,flush=True)
    # systemd upgrades and shutdowns must stop accepting new requests, then
    # let owned migration jobs finish before closing their durable job store.
    # Calling shutdown() from another thread avoids deadlocking serve_forever.
    signal.signal(signal.SIGTERM,lambda *_:threading.Thread(target=server.shutdown,daemon=True).start())
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();jobs.close()


if __name__=='__main__':main()
