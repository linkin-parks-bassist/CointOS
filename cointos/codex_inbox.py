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

from .context import brief, dictated_message
from .codex_steer import NoActiveTurn, SteeringUnavailable
from .voice import voice_stream

SAFE = re.compile(r'^[A-Za-z0-9_-]+$')


def event_text(event):
    return event.get('brief') or brief(event, None)


def addressed_voice(thread, event):
    if dictated_message(event):
        return addressed_message(thread, event)
    return (event.get('publisher') == 'system' and event.get('type') == 'words'
            and event.get('stream') == voice_stream('codex_' + thread, True)
            and bool(event.get('payload', {}).get('recording')))


def addressed_message(thread, event):
    return (event.get('stream') == 'agent.messages'
            and event.get('type') == 'message.sent'
            and (event.get('payload') or {}).get('to') == 'codex_' + thread)


def wakes_idle(thread, event):
    return addressed_voice(thread, event) or addressed_message(thread, event)


def deliver(thread, event):
    from .codex_steer import steer
    return asyncio.run(steer(
        thread, event_text(event), event['id'],
        voice=addressed_voice(thread, event),
        start_if_idle=addressed_message(thread, event),
    ))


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
    message = dict(id=event['id'], **{'from': 'cointos:'+str(event.get('publisher', 'runtime'))},
                   reply_to=payload.get('reply_to'), sent_at=str(event.get('at', '')),
                   text=event_text(event))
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
        saved = json.loads(cursor.read_text()) if cursor.exists() else {'after': initial_after}
        after = saved['after']
        accepted = set(saved.get('accepted', []))
        while not stop.is_set():
            query = urllib.parse.urlencode(dict(follow=1, brief=1, after=after))
            request = urllib.request.Request(url.rstrip('/')+'/external_sessions/'+urllib.parse.quote(identity)+'/inbox?'+query,
                                             headers={'Authorization': 'Bearer '+token})
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    waiting = False
                    for line in response:
                        if stop.is_set():
                            return
                        if waiting and line.startswith(b': keepalive'):
                            raise NoActiveTurn('codex-thread-has-no-active-turn')
                        if not line.startswith(b'data:'):
                            continue
                        event = json.loads(line[5:])
                        if event['seq'] <= after:
                            continue
                        # Read past idle observations so speech or addressed messages can wake the thread.
                        # Persist out-of-order acceptance before replaying the gap.
                        seq = event['seq']
                        if waiting and not wakes_idle(thread, event):
                            continue
                        if seq not in accepted:
                            try:
                                receipt = deliver(thread, event)
                            except NoActiveTurn:
                                if wakes_idle(thread, event):
                                    raise
                                waiting = True
                                continue
                            status = state/(identity+'.delivery.json')
                            temporary = status.with_suffix('.tmp')
                            temporary.write_text(json.dumps({**receipt, 'state': 'accepted', 'at': time.time()}))
                            temporary.replace(status)
                        elif waiting:
                            continue
                        if waiting:
                            accepted.add(seq)
                        else:
                            after = seq
                            accepted.discard(seq)
                        temporary = cursor.with_suffix('.tmp')
                        checkpoint = {'after': after}
                        if accepted:
                            checkpoint['accepted'] = sorted(accepted)
                        temporary.write_text(json.dumps(checkpoint))
                        temporary.replace(cursor)
                        if waiting:
                            break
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
