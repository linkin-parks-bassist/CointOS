"""Dictation output for a single, pinned CointOS subscription."""
import hashlib
from collections import deque
from http.client import HTTPException
import json
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
from concurrent.futures import Future
import urllib.request

from .interactive_mcp import _events_endpoint, call
from .viewer_window import _live

ROOT = Path.home() / '.local/state/cointos/cointel'


def candidates(sessions, identities, root=ROOT, *, jobs=(), switching=False):
    """Only explicitly bound interactive sessions and registered viewers."""
    for job in jobs:
        if (job.get('driver') == 'external' or job.get('successor')
                or job.get('state') not in ('idle', 'queued', 'running', 'waiting')):
            continue
        origin = job.get('origin') or job['id']
        registry = root / 'viewers' / (hashlib.sha256(origin.encode()).hexdigest() + '.json')
        try:
            record = json.loads(registry.read_text())
            if record.get('kind') == 'tui' and _live(record):
                yield record['pid'], 'job:' + job['id'], True
        except (OSError, KeyError, ValueError):
            continue
    for identity in identities:
        ident = identity['id']
        registry = root / 'viewers' / (hashlib.sha256(ident.encode()).hexdigest() + '.json')
        try:
            record = json.loads(registry.read_text())
            pid = record['pid']
            if _live(record) and (not switching or record.get('kind') == 'tui'):
                yield pid, ident, False
        except (OSError, KeyError, ValueError, IndexError):
            continue
    for job in sessions:
        client, ident = job['client'], job['id']
        if ident.startswith(client + '_interactive_'):
            continue
        pid = job.get('pid')
        if client == 'opencode':
            try:
                if json.loads((root / f'active_opencode_{pid}.json').read_text())['id'] != ident:
                    continue
            except (OSError, KeyError, ValueError):
                continue
        elif client == 'codex' and not switching:
            if not pid or not Path(f'/proc/{pid}').exists():
                continue
            pid = job.get('ppid')
        elif client == 'cointos-harness':
            if not pid or not Path(f'/proc/{pid}').exists():
                continue
        else:
            continue
        if pid:
            yield pid, ident, True


def focused(api, *, switching=False):
    # Sample focus while CointOS returns its roster, before subscribing.
    with subprocess.Popen(['/usr/bin/python3', str(Path(__file__).with_name('voice_focus.py')),
                           *(['--switching'] if switching else [])],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as process:
        try:
            sessions = api('external_sessions')
            rows = list(candidates(sessions, api('identities'), jobs=api('ephemera'),
                                   switching=switching))
            output, error = process.communicate(json.dumps(rows), timeout=3)
        finally:
            if process.poll() is None:
                process.kill()
    if process.returncode:
        raise ValueError((error.strip() or 'No focused agent terminal').splitlines()[-1])
    target, external = json.loads(output)
    if switching and external and not target.startswith(('opencode_ses_', 'cointos-harness_', 'job:')):
        raise ValueError('Not a switchable session')
    if external and target.startswith('codex:'):
        _, pid, prefix = target.split(':')
        target = bind_codex(api, int(pid), prefix)
    return target, external


def bind_codex(api, pid, prefix):
    # The dictation venv lacks the WebSocket dependencies of the native client.
    python = Path(__file__).resolve().parents[1] / '.venv/bin/python'
    result = subprocess.run([python, '-m', 'cointos.voice_codex', prefix],
                            text=True, capture_output=True, timeout=4)
    if result.returncode:
        raise ValueError((result.stderr.strip() or 'Cannot resolve Codex thread').splitlines()[-1])
    thread, directory = json.loads(result.stdout)
    target = 'codex_' + thread
    if not any(row['id'] == target for row in api('external_sessions')):
        # A new thread may receive speech before its first CointOS tool call.
        api('external_sessions', {'id': thread, 'client': 'codex', 'pid': pid,
                                  'directory': directory, 'locality': 'hosted', 'provider': 'openai'})
    subprocess.Popen([python, '-m', 'cointos.voice_codex', thread, str(pid)],
                     start_new_session=True, stdin=subprocess.DEVNULL)
    return target


def voice_stream(target, external):
    key = ('session.' if external else 'agent.') + target
    return 'voice.' + hashlib.sha256(key.encode()).hexdigest()[:16]


class Voice:
    def __init__(self, target, *, switch_from=None):
        self.endpoint = _events_endpoint()
        if target == 'focused':
            target, external = focused(self.api, switching=True) if switch_from else focused(self.api)
            if target == switch_from:
                raise ValueError('Already selected')
        else:
            if not any(row['id'] == target for row in self.api('identities')):
                raise ValueError('Unknown agent ' + target)
            external = False
        self.target = target
        self.indicator = None
        self.label = target
        job = None
        if external and target.startswith('job:'):
            job = self.api('ephemera/' + target[4:])
            self.label = job.get('name') or job.get('title') or job['id']
        elif external:
            try:
                self.label = next((row.get('name') for row in self.api('external_sessions')
                                   if row['id'] == target), None) or ''
            except (OSError, ValueError):
                self.label = ''
        self._displayed = None
        self.recording = secrets.token_hex(12)
        self.pending = []
        self.outbox = deque()
        self.retry_at = 0
        # A stable channel per recipient lets the final batch drain after keyup.
        # Deleting a subscription cancels its pending deliveries.
        self.stream = voice_stream(target, external)
        self.api('streams', {'id': self.stream, 'delivery_mode': 'inject'})
        sub = {'id': self.stream, 'stream': self.stream, 'target': target, 'enabled': True}
        if job:
            sub.update(target=job['parent'], execution=job['id'])
        elif external:
            sub.update(target='__interactive__', execution=target)
        try:
            self.api('subscriptions', sub)
        except ValueError:
            if dict(sub, enabled=False) not in self.api('subscriptions'):
                raise
            url, token = self.endpoint
            req = urllib.request.Request(url + '/subscriptions/' + self.stream, b'{"enabled":true}',
                {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}, method='PATCH')
            with urllib.request.urlopen(req, timeout=2) as response:
                response.read()

    def api(self, path, body=None):
        return call(*self.endpoint, path, body, timeout=2)

    def follow_clicks(self, path, stopped, changes):
        """Queue a boundary before resolving focus so new audio cannot leak backwards."""
        def listen():
            current = self.target
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as listener:
                path.unlink(missing_ok=True)
                listener.bind(str(path))
                listener.settimeout(.25)
                while not stopped.is_set():
                    try:
                        listener.recv(1)
                    except socket.timeout:
                        continue
                    if stopped.is_set():
                        break
                    boundary = Future()
                    changes.put(boundary)
                    new = None
                    try:
                        time.sleep(.06)  # allow the compositor to activate the clicked window
                        new = Voice('focused', switch_from=current)
                        new.binding = 'focused'
                        new.indicator = self.indicator
                        current = new.target
                    except (ValueError, OSError, subprocess.SubprocessError):
                        pass
                    finally:
                        boundary.set_result(new)
        threading.Thread(target=listen, daemon=True).start()

    def progress(self, draft=''):
        if self.indicator:
            label = self.label or 'Listening'
            if draft:
                label += '\n' + draft[-110:]
            if self._displayed != label:
                self.indicator('live', label)
                self._displayed = label

    def finish(self):
        self.flush(finishing=True)
        if self.indicator:
            self.indicator('off', '')
        self._displayed = None

    def type(self, chunk):
        self.pending.extend(chunk.split())

    def phrase_end(self):
        # Only the final decoder calls this at a quiet boundary. Stop always
        # drains the buffer through finish(), even for an unfinished sentence.
        if not self.pending:
            return
        last = self.pending[-1].rstrip("\"'”’)]}")
        if last.endswith(('!', '?')) or (
                last.endswith('.') and not last.endswith('..')
                and last.lower() not in {'mr.', 'mrs.', 'ms.', 'dr.', 'prof.', 'vs.', 'e.g.', 'i.e.'}):
            self.flush()

    def flush(self, *, finishing=False):
        if self.pending:
            self.outbox.append({'id': 'speech_' + secrets.token_hex(12), 'stream': self.stream,
                                'type': 'words', 'payload': {'text': ' '.join(self.pending),
                                                             'recording': self.recording}})
            self.pending.clear()
        self.flush_retry(finishing=finishing)

    def flush_retry(self, *, finishing=False):
        if not finishing and time.monotonic() < self.retry_at:
            return
        while self.outbox:
            for attempt in range(3):
                try:
                    self.api('events', self.outbox[0])
                except (OSError, ValueError, HTTPException) as error:
                    # A truncated reply can follow a commit. Replay the same speech ID.
                    if attempt < 2:
                        time.sleep(.1)
                        continue
                    if finishing:
                        raise
                    print(f'voice: delivery deferred ({type(error).__name__})', flush=True)
                    self.retry_at = time.monotonic() + 2
                    self.progress('Delivery delayed · still listening')
                    return
                self.outbox.popleft()
                break
            self.progress()
