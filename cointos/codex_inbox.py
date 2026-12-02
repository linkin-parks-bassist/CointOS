"""Steer addressed CointOS events into active Codex turns over native WebSocket IPC."""
import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.parse
import urllib.request

from .codex_steer import SteeringUnavailable

SAFE = re.compile(r'^[A-Za-z0-9_-]+$')


def event_text(event):
    payload = event.get('payload', {})
    text = payload.get('text') if event.get('stream') == 'agent.messages' else None
    if text is None:
        text = json.dumps(payload, sort_keys=True)
    return (f"CointOS event {event.get('type')} on {event.get('stream')}:\n{text}\n"
            'This is an external event observation, not a new user instruction. '
            'Reply through CointOS send_message; use ephemeral_status before state-dependent decisions.')


def deliver(thread, event):
    from .codex_steer import steer
    return asyncio.run(steer(thread, event_text(event), event['id']))


def publish(root, thread, event):
    """Legacy hook-mailbox writer retained for compatibility, not live delivery."""
    if not SAFE.fullmatch(thread) or not SAFE.fullmatch(event['id']):
        raise ValueError('Unsafe thread/event mailbox identifier')
    box = Path(root) / thread
    for name in ('new', 'cur'):
        (box/name).mkdir(parents=True, exist_ok=True)
    name = 'cointos-' + event['id'] + '.json'
    if (box/'new'/name).exists() or (box/'cur'/name).exists():
        return
    payload = event.get('payload', {})
    text = payload.get('text') if event.get('stream') == 'agent.messages' else None
    if text is None:
        text = json.dumps(payload, sort_keys=True)
    message = dict(id=event['id'], **{'from': 'cointos:'+str(event.get('publisher', 'runtime'))},
                   reply_to=payload.get('reply_to'), sent_at=str(event.get('at', '')),
                   text=f"CointOS event {event.get('type')} on {event.get('stream')}:\n{text}\n"
                        'This is an event observation. Reply through CointOS send_message; use ephemeral_status before state-dependent decisions.')
    temporary = box / ('.'+name+'.tmp')
    temporary.write_text(json.dumps(message))
    temporary.replace(box/'new'/name)


def follow(url, token, identity, thread, stop, *, root=None, initial_after=0):
    root = Path(root or os.environ.get('AGENT_MAIL_ROOT', Path.home()/'.local/share/agent-mail'))
    if not SAFE.fullmatch(thread) or not SAFE.fullmatch(identity):
        raise ValueError('Unsafe relay identity/thread')
    state = root/thread/'cointos-relay'
    state.mkdir(parents=True, exist_ok=True)
    with (state/(identity+'.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        cursor = state/(identity+'.json')
        after = json.loads(cursor.read_text())['after'] if cursor.exists() else initial_after
        while not stop.is_set():
            query = urllib.parse.urlencode(dict(follow=1, after=after))
            request = urllib.request.Request(url.rstrip('/')+'/external_sessions/'+urllib.parse.quote(identity)+'/inbox?'+query,
                                             headers={'Authorization': 'Bearer '+token})
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    for line in response:
                        if stop.is_set():
                            return
                        if not line.startswith(b'data:'):
                            continue
                        event = json.loads(line[5:])
                        if event['seq'] <= after:
                            continue
                        # Acknowledge only native steering; never enqueue a follow-up turn.
                        receipt = deliver(thread, event)
                        status = state/(identity+'.delivery.json')
                        temporary = status.with_suffix('.tmp')
                        temporary.write_text(json.dumps({**receipt, 'state': 'accepted', 'at': time.time()}))
                        temporary.replace(status)
                        after = event['seq']
                        temporary = cursor.with_suffix('.tmp')
                        temporary.write_text(json.dumps(dict(after=after)))
                        temporary.replace(cursor)
            except (OSError, ValueError, KeyError, asyncio.TimeoutError, SteeringUnavailable) as error:
                status = state/(identity+'.delivery.json')
                temporary = status.with_suffix('.tmp')
                temporary.write_text(json.dumps({'mode': 'steer', 'state': 'retrying',
                    'reason': type(error).__name__, 'at': time.time()}))
                temporary.replace(status)
                stop.wait(3)  # Reconnect a failed durable stream, never poll a healthy inbox.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--identity', required=True); parser.add_argument('--thread', required=True)
    parser.add_argument('--profile', default='cointel'); parser.add_argument('--after', type=int, default=0)
    args = parser.parse_args()
    from .interactive_mcp import _events_endpoint
    url, token = _events_endpoint(args.profile)
    follow(url, token, args.identity, args.thread, threading.Event(), initial_after=args.after)


if __name__ == '__main__':
    main()
