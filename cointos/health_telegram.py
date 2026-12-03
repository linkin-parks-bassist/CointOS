"""Durable Telegram replies to the independent health responder.

Consume the existing authenticated source's events; never compete for getUpdates.
"""
import argparse
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import shlex
import subprocess
import sys
import time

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
    with sqlite3.connect(Path(events_db).resolve().as_uri() + '?mode=ro', uri=True, timeout=2) as db:
        sources = [json.loads(row[0]) for row in db.execute("SELECT body FROM objects WHERE kind='sources'")]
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
        save(cursor_path, {'after': seq})


def chat_once(request, state_dir):
    """Resume a known incident or give an older quoted report to a fresh responder."""
    incident = re.search(r'\bhealth_[A-Za-z0-9_-]+', request['quote'])
    records = health.diagnostic_sessions(state_dir)
    if incident:
        records = [record for record in records if record['incident'] == incident.group()]
    elif request['quote']:
        records = []  # An old alert must not silently select an unrelated incident.
    record = records[0] if records else None
    event_id = record['incident'] if record else 'health_chat_' + hashlib.sha256(request['id'].encode()).hexdigest()[:16]
    send_command = shlex.join([sys.executable, '-m', 'cointos.health_telegram',
                              '--send-request', request['id'], '--text'])
    prompt = (
        'David is addressing the independent CointOS health responder through Telegram. '
        'Follow his request and retain responsibility for repairs and prevention. '
        'Keep work scoped to CointOS and host health; never access Personal or work directories. '
        'Use the health knowledge tree for prior evidence. Apply safe reversible repairs and verify them. '
        'Do not launch subagents. Communication is a deliberate act: to send any acknowledgement, '
        'answer, progress update or failure notice to David, explicitly invoke the shell tool with '
        f'{send_command} followed by your shell-quoted message. '
        'This command sends to this request’s originating Telegram chat and returns a delivery receipt. '
        'Ordinary assistant text, conclusions, hook responses and process completion stay internal. '
        'Choose purposeful messages for David; never send maintenance-hook chatter. '
        f'Include incident {event_id} when sending an incident report. '
        'A direct user question requires an answer even when routine autonomous alerts would stay silent.\n\n'
        f'Quoted health report:\n{request["quote"] or "(none)"}\n\n'
        f'David says:\n{request["text"]}\n'
    )
    cmd = [health.DEFAULT_OPENCODE_BIN, 'run', '--format', 'json', '--model', health.DEFAULT_DIAG_MODEL]
    if record:
        cmd += ['--session', record['session_id'], '--fork']
    cmd += [prompt]
    env = dict(os.environ, KT_ACTOR='cointos-health', COINTOS_HEALTH_DIAGNOSTIC_DEPTH='2')
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               cwd=str(state_dir), env=env)
    for line in process.stdout:
        print(line, end='', flush=True)
        try:
            item = json.loads(line)
        except ValueError:
            continue
        session = item.get('sessionID')
        if session:
            save(Path(state_dir) / 'sessions' / (hashlib.sha256(event_id.encode()).hexdigest() + '.json'),
                 {'incident': event_id, 'session_id': session, 'model': health.DEFAULT_DIAG_MODEL,
                  'summary': request['text'][:120], 'updated_at': time.time(), 'depth': 1,
                  'type': 'operator.telegram', 'target': str(request['chat_id'])})
    return process.wait()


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
        for path in sorted((state_dir / 'telegram-inbox').glob('*.json')):
            request = json.loads(path.read_text())
            if request['status'] in ('done', 'failed', 'interrupted'):
                continue
            if request['status'] == 'pending':
                request['status'] = 'running'
                save(path, request)
                code = chat_once(request, state_dir)
                request['status'] = 'done' if code == 0 else 'failed'
                request['exit_code'] = code
            else:
                # Interrupted runs and legacy automatically captured answers stay local.
                # Replaying either could repeat repairs or send unintended transcript text.
                request['status'] = 'interrupted'
            request.pop('answer', None)
            save(path, request)


def watch():
    process = None
    while not health.STOP_EVENT.is_set():
        try:
            collect_once()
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
