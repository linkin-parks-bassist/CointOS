"""Durable Telegram replies to the independent health responder.

Consume the existing authenticated source's events; never compete for getUpdates.
"""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import shlex
import subprocess
import sys
import tempfile
import threading
import time

from cointos_scheduler.client import native_message_id as request_message_id, opencode as native

from . import health_sidecar as health

LOG = logging.getLogger(__name__)


def poll(config, cursor, now):
    """Keep the sole Telegram poller and route addressed health requests separately."""
    from .sources import telegram
    observations, cursor = telegram(config, cursor, now)
    for item in observations:
        if item['type'] == 'telegram.message' and addressed_message(item['payload'], config):
            item['payload']['route'] = 'health-sidecar'
    return observations, cursor


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(f'.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    temporary.replace(path)


def addressed_message(payload, source):
    message = payload.get('message') or {}
    if payload.get('bot') != source.get('bot'):
        return None
    users = source.get('allowed_users') or [source.get('user_id')]
    chats = source.get('allowed_chats') or [source.get('chat_id')]
    actor = (message.get('from') or {}).get('id')
    chat = (message.get('chat') or {}).get('id')
    if actor is None or actor not in users:
        return None
    if chat is None or chat not in chats:
        return None
    text = message.get('text') or ''
    quoted = message.get('reply_to_message') or {}
    quote = quoted.get('text') or ''
    command = re.match(r'^/health(?:@\w+)?(?:\s+|$)', text, re.I)
    health_reply = (quoted.get('from') or {}).get('is_bot') and quote.startswith('[health-sidecar]')
    if not command and not health_reply:
        return None
    text = text[command.end():].strip() if command else text.strip()
    if not text:
        text = 'What is the current health status?'
    return {'text': text[:16000], 'quote': quote[:16000],
            'chat_id': message['chat']['id'], 'bot': payload['bot'],
            'message_id': message.get('message_id')}


def collect_once(state_dir=health.DEFAULT_STATE_DIR, events_db=health.DEFAULT_EVENTS_DB):
    """Persist addressed requests before advancing the local source cursor."""
    state_dir = Path(state_dir)
    cursor_path = state_dir / 'telegram-cursor.json'
    with closing(sqlite3.connect(Path(events_db).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        sources = [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM objects WHERE kind='sources' AND json_extract(body,'$.bot')=?", (health.DEFAULT_BOT,))]
        sources = [source for source in sources if source.get('bot') == health.DEFAULT_BOT
                   and source.get('enabled', True) and source.get('stream')]
        if not cursor_path.exists():
            save(cursor_path, {'after': db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]})
        after = json.loads(cursor_path.read_text())['after']
        rows = []
        for source in sources:
            rows.extend((row, source) for row in db.execute(
                'SELECT seq,id,type,payload,publisher FROM events WHERE stream=? AND seq>? ORDER BY seq LIMIT 100',
                (source['stream'], after)))
    # Cap the merged prefix, so one source's later events cannot skip another
    # source's unconsumed batch when a deployment binds more than one stream.
    for row, source in sorted(rows, key=lambda item: item[0][0])[:100]:
        seq, event_id, kind, raw, publisher = row
        if kind == 'telegram.message' and publisher == 'source:' + source['id']:
            request = addressed_message(json.loads(raw), source)
            if request:
                request.update(id=event_id, status='pending', created_at=time.time())
                path = state_dir / 'telegram-inbox' / (hashlib.sha256(event_id.encode()).hexdigest() + '.json')
                if not path.exists():
                    save(path, request)
    if rows:
        save(cursor_path, {'after': seq})
    return len(rows) >= 100


def pending_requests(state_dir):
    inbox = state_dir / 'telegram-inbox'
    pending = []
    for path in inbox.glob('*.json'):
        request = json.loads(path.read_text())
        if request['status'] == 'pending':
            pending.append((path, request))
    return sorted(pending, key=lambda item: (item[1].get('created_at', 0), item[0].name))


def send_command(request):
    return shlex.join([sys.executable, '-m', 'cointos.health_telegram',
                       '--send-request', request['id'], '--text'])


@contextmanager
def chat_server(state_dir, env):
    # Keep the responder independent of the controller and scheduler it repairs.
    password = secrets.token_urlsafe(32)
    env = {**env, 'OPENCODE_PASSWORD': password}
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            [health.DEFAULT_OPENCODE_BIN, 'serve', '--hostname', '127.0.0.1', '--port', '0'],
            cwd=state_dir, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                match = re.search(rb'server listening on (http://127\.0\.0\.1:\d+)',
                                  os.pread(log.fileno(), 65536, 0))
                if match:
                    yield match[1].decode(), password, env
                    return
                time.sleep(.05)
            raise RuntimeError('health chat server did not start')
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def incident_in(quote):
    match = re.search(r'\bhealth_[A-Za-z0-9_-]+', quote)
    return match.group() if match else None


def steer_followups(state_dir, request, event_id, url, password, session):
    """Use the same native steering delivery as managed CointOS agents."""
    for path, followup in pending_requests(state_dir):
        if (followup['bot'], followup['chat_id']) != (request['bot'], request['chat_id']):
            continue
        quote = followup.get('quote', '')
        if quote and quote != request.get('quote') and incident_in(quote) != event_id:
            continue
        text = (
            'David sent a follow-up through Telegram while you were working. Incorporate it now. '
            'Use this request’s explicit send command for any Telegram response: '
            f'{send_command(followup)} followed by your shell-quoted message. '
            'Address related messages together when a single answer suffices.\n\n'
            + followup['text']
        )
        try:
            native(url, password, f'session/{session}/prompt', {
                'id': request_message_id(followup['id']), 'text': text,
                'resume': True, 'delivery': 'steer',
            }, timeout=5)
        except (OSError, ValueError):
            LOG.warning('Health Telegram steering will retry on the next admission pass.')
            break
        followup['status'] = 'running'
        save(path, followup)
        yield path, followup


def chat_once(request, state_dir):
    """Resume a known incident or give an older quoted report to a fresh responder."""
    incident = incident_in(request['quote'])
    records = health.diagnostic_sessions(state_dir)
    if incident:
        records = [record for record in records if record['incident'] == incident]
    elif request['quote']:
        records = []  # An old alert must not silently select an unrelated incident.
    record = records[0] if records else None
    event_id = record['incident'] if record else 'health_chat_' + hashlib.sha256(request['id'].encode()).hexdigest()[:16]
    prompt = (
        'David is addressing the independent CointOS health responder through Telegram. '
        'Follow his request and retain responsibility for repairs and prevention. '
        f'{health.HEALTH_REPAIR_POLICY}\n'
        'Use the health knowledge tree for prior evidence. Apply safe reversible repairs and verify them. '
        'Do not launch subagents. Communication is a deliberate act: to send any acknowledgement, '
        'answer, progress update or failure notice to David, explicitly invoke the shell tool with '
        f'{send_command(request)} followed by your shell-quoted message. '
        'This command sends to this request’s originating Telegram chat and returns a delivery receipt. '
        'Ordinary assistant text, conclusions, hook responses and process completion stay internal. '
        'Answer quick questions directly. For a longer operation, acknowledge promptly before starting '
        'the work. Send further updates only when the operator needs to know about a material change. '
        'Never send maintenance-hook chatter. '
        f'Include incident {event_id} when sending an incident report. '
        'A direct user question requires an answer even when routine autonomous alerts would stay silent.\n\n'
        f'Quoted health report:\n{request["quote"] or "(none)"}\n\n'
        f'David says:\n{request["text"]}\n'
    )
    env = dict(os.environ, KT_ACTOR='cointos-health', COINTOS_HEALTH_DIAGNOSTIC_DEPTH='2')
    with chat_server(state_dir, env) as (url, password, env):
        if record:
            created = native(url, password, f"session/{record['session_id']}/fork", {}, timeout=15)
        else:
            created = native(url, password, 'session', {'directory': str(state_dir)}, timeout=15)
        session = created['data']['id']
        latest = f'session/{session}/message?limit=1&order=desc&type=user'
        before = native(url, password, latest, timeout=5)['data']
        cmd = [health.DEFAULT_OPENCODE_BIN, 'run', '--server', url, '--session', session,
               '--format', 'json', '--model', health.DEFAULT_DIAG_MODEL, prompt]
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, cwd=state_dir, env=env)
        stop = threading.Event()
        injected = []

        def admit():
            initial_prompt_admitted = False
            while not stop.wait(1):
                if not initial_prompt_admitted:
                    try:
                        initial_prompt_admitted = native(url, password, latest, timeout=5)['data'] != before
                    except (OSError, ValueError):
                        continue
                if initial_prompt_admitted:
                    injected.extend(steer_followups(state_dir, request, event_id, url, password, session))

        thread = threading.Thread(target=admit, daemon=True)
        thread.start()
        try:
            for line in process.stdout:
                print(line, end='', flush=True)
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if item.get('sessionID') == session:
                    save(state_dir / 'sessions' / (hashlib.sha256(event_id.encode()).hexdigest() + '.json'),
                         {'incident': event_id, 'session_id': session, 'model': health.DEFAULT_DIAG_MODEL,
                          'summary': request['text'][:120], 'updated_at': time.time(), 'depth': 1,
                          'type': 'operator.telegram', 'target': str(request['chat_id'])})
            code = process.wait()
        finally:
            stop.set()
            thread.join()
        if code == 0 and injected:
            try:
                native(url, password, f'experimental/session/{session}/wait', {})
            except (OSError, ValueError):
                code = 1
        for path, followup in injected:
            finish(path, followup, code)
        return code


def finish(path, request, code):
    request.update(status='done' if code == 0 else 'failed', exit_code=code)
    request.pop('answer', None)
    save(path, request)


def send_request(request_id, text, state_dir=health.DEFAULT_STATE_DIR):
    """Send only through an explicit agent tool invocation, bound to its request."""
    if not text.strip():
        raise ValueError('message must be non-empty')
    path = Path(state_dir) / 'telegram-inbox' / (hashlib.sha256(request_id.encode()).hexdigest() + '.json')
    request = json.loads(path.read_text())
    if request['id'] != request_id:
        raise ValueError('request identity mismatch')
    return health.send_telegram(text, chat_id=request['chat_id'], bot=request['bot'])


def drain(state_dir=health.DEFAULT_STATE_DIR):
    state_dir = Path(state_dir)
    with (state_dir / 'telegram-worker.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        for path in (state_dir / 'telegram-inbox').glob('*.json'):
            request = json.loads(path.read_text())
            if request['status'] in ('running', 'answered'):
                # Never replay a possibly applied repair or send captured text.
                request['status'] = 'interrupted'
                request.pop('answer', None)
                save(path, request)
        while queued := pending_requests(state_dir):
            path, request = queued[0]
            request['status'] = 'running'
            save(path, request)
            try:
                code = chat_once(request, state_dir)
            except (OSError, RuntimeError):
                LOG.exception('Health Telegram responder failed.')
                code = 1
            finish(path, request, code)


def watch():
    from .storage import file_revision
    process = None
    previous = None
    while not health.STOP_EVENT.is_set():
        try:
            current = file_revision(Path(health.DEFAULT_EVENTS_DB))
            if current is None or current != previous:
                previous = None if collect_once() else current
            pending = any(json.loads(path.read_text()).get('status') in ('pending', 'running', 'answered')
                          for path in (health.DEFAULT_STATE_DIR / 'telegram-inbox').glob('*.json'))
            if pending and (process is None or process.poll() is not None):
                # Reuse the diagnostic's independent scope limits while keeping a separate
                # single chat worker, so a daemon restart cannot kill the user's reply.
                command = health.build_diag_command({'id': 'telegram-chat'}, '')
                start = command.index('env')
                command[start:] = ['env', 'KT_ACTOR=cointos-health', sys.executable,
                                   '-m', 'cointos.health_telegram', '--drain']
                command = [arg.replace('cointos-health-diag-telegram-chat', 'cointos-health-chat') for arg in command]
                with (health.DEFAULT_STATE_DIR / 'telegram-chat.log').open('a') as output:
                    process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT,
                                               cwd=str(health.DEFAULT_STATE_DIR), start_new_session=True)
        except Exception as error:
            LOG.warning('Health Telegram bridge retrying (%s).', type(error).__name__)
        health.STOP_EVENT.wait(3)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--drain', action='store_true')
    parser.add_argument('--send-request', help='Explicitly send a message for this request ID')
    parser.add_argument('--text', help='Purposeful operator message')
    args = parser.parse_args()
    if args.send_request:
        if not args.text:
            parser.error('--send-request requires --text')
        print(json.dumps(send_request(args.send_request, args.text)))
    elif args.drain:
        drain()
