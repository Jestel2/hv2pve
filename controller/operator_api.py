"""Private operator API: kernel-authenticated Unix HTTP, no public listener.

Remote administrators can use this client through their existing trusted SSH
connection. Browser access requires a separately authenticated gateway; this
worker never trusts a browser-supplied identity or accepts credentials in JSON.
"""
import argparse
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
from socketserver import ThreadingUnixStreamServer
import struct
import uuid
import signal
import threading

from jobs import Jobs, JobConflict


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass

    def uid(self):
        return struct.unpack('3i',self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))[1]

    def response(self,data,status=200):
        body=json.dumps(data).encode();self.send_response(status)
        self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def error_response(self,error):
        status=403 if isinstance(error,PermissionError) else 409 if isinstance(error,JobConflict) else 404 if isinstance(error,FileNotFoundError) else 400
        self.response({'error':str(error)},status)

    def do_POST(self):
        try:
            self.server.jobs.authenticated(self.uid())
            if self.path!='/v1/jobs':raise ValueError('Unknown route')
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=32768 or self.headers.get_content_type()!='application/json':raise ValueError('Bounded JSON request required')
            job=self.server.jobs.submit(self.uid(),json.loads(self.rfile.read(size)))
            self.response(job,202)
        except (PermissionError,ValueError,OSError,KeyError,TypeError) as error:self.error_response(error)

    def do_GET(self):
        try:
            self.server.jobs.authenticated(self.uid())
            if self.path=='/v1/capabilities':
                return self.response({'actions':sorted(self.server.jobs.actions),'production_execution':False,'authentication':'unix-peer','idempotent_requests':True})
            parts=self.path.strip('/').split('/')
            if len(parts)!=3 or parts[:2]!=['v1','jobs']:raise ValueError('Unknown route')
            self.response(self.server.jobs.get(self.uid(),parts[2]))
        except (PermissionError,ValueError,OSError,KeyError,TypeError) as error:self.error_response(error)


class Connection(http.client.HTTPConnection):
    def __init__(self,path):super().__init__('localhost',timeout=15);self.path=str(path)
    def connect(self):self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);self.sock.settimeout(self.timeout);self.sock.connect(self.path)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket',type=Path,required=True)
    commands=parser.add_subparsers(dest='command',required=True)
    serve=commands.add_parser('serve');serve.add_argument('--state-root',type=Path,required=True)
    serve.add_argument('--layout',choices=['flat','case'],default='flat');serve.add_argument('--pve-host',required=True)
    serve.add_argument('--pve-local',action='store_true');serve.add_argument('--environment',type=Path)
    submit=commands.add_parser('submit');submit.add_argument('--migration-id',required=True);submit.add_argument('--action',required=True)
    submit.add_argument('--sequence',type=int)
    submit.add_argument('--request-id',default=None,help='Reuse this UUID when checking/retrying an uncertain submission')
    get=commands.add_parser('get');get.add_argument('--job-id',required=True)
    commands.add_parser('capabilities')
    args=parser.parse_args()
    if args.command=='serve':
        if args.socket.exists():parser.error('Socket already exists; inspect its owner before retry')
        args.socket.parent.mkdir(parents=True,exist_ok=True)
        jobs=Jobs(args.state_root,Path(__file__).with_name('hv2pve.py'),args.pve_host,local=args.pve_local,layout=args.layout,
                  environment=json.loads(args.environment.read_text()) if args.environment else None)
        previous=os.umask(0o077)
        try:server=ThreadingUnixStreamServer(str(args.socket),Handler)
        finally:os.umask(previous)
        os.chmod(args.socket,0o600)
        server.jobs=jobs
        # Shutdown runs outside serve_forever's thread so SIGTERM can drain
        # active operations without deadlocking or fabricating job completion.
        signal.signal(signal.SIGTERM,lambda *_:threading.Thread(target=server.shutdown,daemon=True).start())
        try:server.serve_forever()
        except KeyboardInterrupt:pass
        finally:server.server_close();jobs.close();args.socket.unlink(missing_ok=True)
        return
    connection=Connection(args.socket)
    if args.command=='submit':
        payload={'migration_id':args.migration_id,'action':args.action,'request_id':args.request_id or str(uuid.uuid4())}
        if args.sequence is not None:payload['sequence']=args.sequence
        connection.request('POST','/v1/jobs',json.dumps(payload),{'Content-Type':'application/json'})
    else:connection.request('GET','/v1/jobs/'+args.job_id if args.command=='get' else '/v1/capabilities')
    response=connection.getresponse();print(response.read().decode());connection.close()
    if response.status>=400:raise SystemExit(2)


if __name__=='__main__':main()
