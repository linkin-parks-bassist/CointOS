"""Dictation output for a single, pinned CointOS subscription."""
import hashlib
from collections import deque
import json
import math
from pathlib import Path
import secrets
import subprocess
import time
import urllib.request

from .interactive_mcp import _events_endpoint, call
from .viewer_window import _live

ROOT = Path.home() / '.local/state/cointos/cointel'


def candidates(sessions, identities, root=ROOT):
    """Only explicitly bound interactive sessions and registered identity viewers."""
    for identity in identities:
        ident = identity['id']
        registry = root / 'viewers' / (hashlib.sha256(ident.encode()).hexdigest() + '.json')
        try:
            record = json.loads(registry.read_text())
            pid = record['pid']
            if _live(record):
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
        elif client == 'codex':
            if not pid or not Path(f'/proc/{pid}').exists():
                continue
            pid = job.get('ppid')
        else:
            continue
        if pid:
            yield pid, ident, True


def focused(api):
    # Sample focus while CointOS returns its roster, before subscribing.
    with subprocess.Popen(['/usr/bin/python3', str(Path(__file__).with_name('voice_focus.py'))],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as process:
        try:
            rows = list(candidates(api('external_sessions'), api('identities')))
            output, error = process.communicate(json.dumps(rows), timeout=3)
        finally:
            if process.poll() is None:
                process.kill()
    if process.returncode:
        raise ValueError(error.strip() or 'No focused agent terminal')
    target, external = json.loads(output)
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
    PAUSE_SECONDS = 2.0

    def __init__(self, target):
        self.endpoint = _events_endpoint()
        if target == 'focused':
            target, external = focused(self.api)
        else:
            if not any(row['id'] == target for row in self.api('identities')):
                raise ValueError('Unknown agent ' + target)
            external = False
        self.target = target
        self.indicator = None
        self.label = target
        if external:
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
        if external:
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
                except (OSError, ValueError) as error:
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


class VoicePause:
    """Measure quiet in captured samples, using Parakeet token times for calibration."""

    def __init__(self, rate, envelope):
        self.rate = rate
        self.envelope = envelope
        self.threshold = .04
        self.quiet = 0

    def calibrate(self, samples, result):
        import statistics

        levels = []
        radius = int(.08 * self.rate)
        for token, seconds in zip(result.tokens, result.timestamps):
            if not any(c.isalnum() for c in token):
                continue
            center = round(seconds * self.rate)
            window = samples[max(0, center - radius):center + radius]
            if len(window):
                level = self.envelope.amplitude(math.sqrt(float(window.dot(window)) / len(window)))
                if level > .04:
                    levels.append(level)
        if levels:
            # The meter spans 43 dB. Leave room for softer syllables.
            self.threshold = max(.04, statistics.median(levels) - 18 / 43)

    def update(self, count):
        if self.envelope.value >= self.threshold:
            self.quiet = 0
        else:
            self.quiet += count
        return self.quiet >= Voice.PAUSE_SECONDS * self.rate
