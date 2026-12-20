"""Issue access-only worker credentials through the canonical stock OpenCode login."""
import asyncio
import contextlib
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
import socketserver
import sqlite3
import subprocess
import tempfile
import threading
import time

from . import discovery, lifecycle_push, processes
from .client import opencode as native

METHOD = 'chatgpt-token-sharing'
PLACEHOLDER = 'cointos-managed-access-only'


def resolve(executable, directory, env):
    """Dispatch a native command after provider/plugin activation, without inference."""
    password = secrets.token_urlsafe(32)
    log_path = Path(directory) / 'server.log'
    with log_path.open('wb') as log:
        process = subprocess.Popen([executable, 'serve', '--hostname', '127.0.0.1', '--port', '0'],
                                   cwd=directory, env={**env, 'OPENCODE_PASSWORD': password},
                                   stdout=log, stderr=log)
    session = None
    url = None
    try:
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            matches = re.findall(r'server listening on (http://127\.0\.0\.1:\d+)', log_path.read_text(errors='replace'))
            if matches:
                url = matches[-1]
                break
            time.sleep(.05)
        if not url:
            raise RuntimeError('Canonical credential resolver did not start')
        session = native(url, password, 'session', {'title': 'Credential resolution'}, timeout=5)['data']['id']
        native(url, password, f'session/{session}/command', {'name': 'cointos-resolve', 'text': ''}, timeout=35)
    finally:
        if session:
            with contextlib.suppress(OSError, ValueError):
                native(url, password, f'session/{session}', method='DELETE', timeout=3)
        processes.stop(process.pid, process=process)


def account(backend):
    if backend.get('mode') != 'opencode' or backend.get('provider') != 'openai' or not backend.get('source_db'):
        return None
    row = discovery._selected_row(discovery._credential_rows(backend['source_db'], 'openai'))
    if not row:
        raise ValueError('Selected OpenAI credential is unavailable')
    if json.loads(row['value']).get('methodID') == METHOD:
        return row
    return None


def access(backend, ident, config, executable):
    def selected():
        row = account(backend)
        if not row or row['id'] != ident:
            raise ValueError('Selected OpenAI credential changed')
        return json.loads(row['value'])

    value = selected()
    if value['expires'] <= time.time() * 1000 + 300_000:
        # Stock OpenCode coordinates with standalone clients using the canonical
        # database, its native refresh lock and its own token-exchange protocol.
        with tempfile.TemporaryDirectory(prefix='cointos-credential-') as tmp:
            receipt = Path(tmp) / 'resolved'
            opts = config.get('opencode_discovery')
            opts = opts if isinstance(opts, dict) else {}
            xdg = discovery.default_xdg()
            for key in ('XDG_STATE_HOME', 'XDG_CACHE_HOME'):
                if opts.get(key.lower()):
                    xdg[key] = str(Path(opts[key.lower()]).expanduser())
            xdg.update(XDG_DATA_HOME=str(Path(backend['source_db']).resolve().parents[1]), XDG_CONFIG_HOME=tmp)
            env = {**os.environ, **xdg, 'COINTOS_RESOLVE_ID': ident, 'COINTOS_RESOLVE_RECEIPT': str(receipt),
                   'OPENCODE_CONFIG_PROJECT_DISABLE': '1', 'OPENCODE_CONFIG_CONTENT': json.dumps({
                       'plugins': [str(Path(__file__).with_name('credential_resolver'))]})}
            env.pop('OPENCODE_CONFIG', None)
            resolve(executable, tmp, env)
            if not receipt.exists():
                raise RuntimeError('OpenCode could not resolve its selected login')
        value = selected()
    if not value.get('access') or value['expires'] <= time.time() * 1000:
        raise RuntimeError('OpenCode returned an expired access token')
    return {'type': 'oauth', 'methodID': METHOD, 'metadata': value.get('metadata', {}),
            'access': value['access'], 'expires': value['expires'], 'refresh': PLACEHOLDER}


def renew_rejected(backend, ident, previous_access, config, executable):
    """Only invalidate the precise access generation the worker actually used."""
    if not previous_access:
        return False
    with contextlib.closing(sqlite3.connect(Path(backend['source_db']).absolute().as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute("""UPDATE credential SET value=json_set(value, '$.expires', 1)
                      WHERE id=? AND integration_id='openai'
                        AND json_extract(value,'$.methodID')=?
                        AND json_extract(value,'$.access')=?""",
                   (ident, METHOD, previous_access))
    return access(backend, ident, config, executable)['access'] != previous_access


def seed(path, row):
    """Replace even a newer local copy before native code can redeem its grant.

    The worker row keeps the canonical access token and its real expiry. The
    context hook refreshes this row from the parent before every provider
    request, but native code can resolve credentials while location services
    reload the plugin (for example when draining a session after a location
    switch). An already-expired placeholder row would make that stock fallback
    redeem or reject the placeholder as if the login had been revoked.
    """
    if not path.exists():
        return
    with contextlib.closing(sqlite3.connect(path.absolute().as_uri() + '?mode=rw', uri=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='credential'").fetchone():
            return
        others = discovery._credential_rows_from(db, 'openai')
        if any(old['id'] != row['id'] for old in others):
            raise discovery.CredentialAccountMismatch('Worker holds another OpenAI login')
        value = json.loads(row['value'])
        value['refresh'] = PLACEHOLDER
        fields = {**row, 'value': json.dumps(value)}
        columns = discovery._CREDENTIAL_COLUMNS
        db.execute('INSERT INTO credential (' + ','.join(columns) + ') VALUES (' +
                   ','.join('?' for _ in columns) + ') ON CONFLICT(id) DO UPDATE SET value=excluded.value',
                   tuple(fields[key] for key in columns))


def listener(directory, backend, ident, config, executable):
    """Only the native instance can open the socket inside its private state directory."""
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path not in ('/', '/ready'):
                self.send_error(404)
                return
            try:
                if self.path == '/ready':
                    with self.server.seed_lock:
                        value = access(backend, ident, config, executable)
                        self.server.last_issued = value['access']
                        row = account(backend)
                        if not row or row['id'] != ident:
                            raise ValueError('Selected OpenAI credential changed')
                        seed(directory / 'data/opencode/opencode.db', row)
                        self.server.ready = True
                    self.send_response(204)
                    self.end_headers()
                    return
                value = access(backend, ident, config, executable)
                self.server.last_issued = value['access']
            except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
                self.send_error(503, 'OpenAI login could not issue an access token')
                return
            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    path = directory / 'openai-access.sock'
    path.unlink(missing_ok=True)
    # sockaddr_un has a short path limit. Opening the directory first also
    # works when the configured state root has a long absolute path.
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        server = Server(f'/proc/self/fd/{fd}/{path.name}', Handler)
        server.last_issued = None
        server.ready = False
        server.seed_lock = threading.Lock()
        path.chmod(0o600)
    finally:
        os.close(fd)
    return server


async def propagate(backend, ident, worker_db, process, server):
    """Subscribe first, reconcile the current generation, then await SQLite commits."""
    source = Path(backend['source_db'])
    watcher = lifecycle_push.LifecycleWatcher(source.parent, source.name).start()
    dirty = watcher.subscribe()
    loop = asyncio.get_running_loop()
    pidfd = os.pidfd_open(process.pid)
    loop.add_reader(pidfd, dirty.set)
    loop.add_reader(server, server._handle_request_noblock)
    last_value = None
    try:
        while process.poll() is None:
            dirty.clear()
            # Account removal and replacement are also commit events. Keep the
            # subscription while access() refuses an absent or different login.
            try:
                row = account(backend)
                if row and row['id'] == ident and row['value'] != last_value:
                    with server.seed_lock:
                        seed(worker_db, row)
                    last_value = row['value']
            except (OSError, sqlite3.Error, ValueError, discovery.CredentialAccountMismatch):
                last_value = None
            await dirty.wait()
    finally:
        loop.remove_reader(pidfd)
        os.close(pidfd)
        loop.remove_reader(server)
        watcher.close()


def serve(server, process, backend, ident, worker_db):
    def run():
        with server:
            asyncio.run(propagate(backend, ident, worker_db, process, server))
    threading.Thread(target=run, daemon=True).start()
