"""Single-operator console authentication; passwords exist only in requests.

The durable record contains a salted scrypt verifier. Sessions are random,
memory-only and expire after eight hours. Commissioning is explicitly enabled
at process startup and permanently closes after the first account is created.
Remote production deployments must use TLS; commissioning is not auto-enabled.
"""
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import threading
import time
from state import atomic_json


class ConsoleAuth:
    def __init__(self, root, commissioning=False):
        self.path = Path(root)/'operator.json'
        self.commissioning = commissioning
        self.sessions = {}
        self.lock = threading.Lock()
        self.failures = {}

    def status(self):
        return {'configured': self.path.exists(), 'commissioning': self.commissioning and not self.path.exists()}

    def login(self, payload, address):
        if set(payload) != {'username', 'password'}:
            raise ValueError('Username and password are required')
        username, password = payload['username'], payload['password']
        if not isinstance(username, str) or not isinstance(password, str) or not 12 <= len(password) <= 256 or not 1 <= len(username) <= 80:
            raise ValueError('Use a username and a password of 12–256 characters')
        with self.lock:
            previous = [t for t in self.failures.get(address, []) if t > time.monotonic()-300]
            if len(previous) >= 10:
                raise PermissionError('Too many attempts; retry in five minutes')
            if not self.path.exists():
                if not self.commissioning:
                    raise PermissionError('Initial operator setup is disabled')
                salt = secrets.token_hex(16)
                digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
                atomic_json(self.path, {'username': username, 'salt': salt, 'verifier': digest})
                self.path.chmod(0o600)
            record = json.loads(self.path.read_text())
            digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(record['salt']), n=16384, r=8, p=1).hex()
            if username != record['username'] or not hmac.compare_digest(digest, record['verifier']):
                self.failures[address] = previous+[time.monotonic()]
                raise PermissionError('Invalid operator credentials')
            self.failures.pop(address, None)
            token = secrets.token_urlsafe(32)
            self.sessions[token] = time.monotonic()+28800
            return token

    def authenticated(self, cookie):
        from http.cookies import SimpleCookie
        try:
            value = SimpleCookie(cookie).get('hv2pve_session')
            return bool(value and self.sessions.get(value.value, 0) > time.monotonic())
        except Exception:
            return False

    def logout(self, cookie):
        from http.cookies import SimpleCookie
        try:
            value = SimpleCookie(cookie).get('hv2pve_session')
            if value:
                self.sessions.pop(value.value, None)
        except Exception:
            pass
