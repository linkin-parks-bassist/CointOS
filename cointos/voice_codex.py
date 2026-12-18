"""Resolve a terminal title against loaded Codex threads and reuse native steering."""
import asyncio
import hashlib
import json
import os
import select
import sys
import threading

from .codex_steer import Control


async def resolve(control, prefix):
    params = {}
    if not prefix:
        raise ValueError('No Codex thread ID or name')
    by_name = prefix.startswith('name-')
    matches = set()
    while True:
        page = await control.rpc('thread/loaded/list', params)
        matches.update(thread for thread in page['data'] if by_name or thread.startswith(prefix))
        if not page.get('nextCursor'):
            break
        params['cursor'] = page['nextCursor']
    if by_name:
        named = []
        for thread in matches:
            reply = await control.rpc('thread/read', {'threadId': thread, 'includeTurns': False})
            info = reply['thread']
            name = info.get('name')
            if name and 'name-' + hashlib.sha256(name.encode()).hexdigest() == prefix:
                named.append((thread, info['cwd']))
        if len(named) != 1:
            raise ValueError('Expected one loaded Codex thread with this exact name')
        return named[0]
    if len(matches) != 1:
        raise ValueError('Expected one loaded Codex thread for this terminal')
    thread = matches.pop()
    reply = await control.rpc('thread/read', {'threadId': thread, 'includeTurns': False})
    return thread, reply['thread']['cwd']


async def lookup(prefix):
    async with Control() as control:
        return await resolve(control, prefix)


def relay(thread, pid):
    from .codex_inbox import follow
    from .interactive_mcp import _events_endpoint
    url, token = _events_endpoint()
    with os.fdopen(os.pidfd_open(pid), 'rb', buffering=0) as handle:
        stop = threading.Event()

        def watch_terminal():
            select.select([handle], [], [])
            stop.set()

        threading.Thread(target=watch_terminal, daemon=True).start()
        # follow owns the per-thread nonblocking lock. A second listener exits.
        follow(url, token, 'codex_' + thread, thread, stop)


if __name__ == '__main__':
    if len(sys.argv) == 2:
        print(json.dumps(asyncio.run(lookup(sys.argv[1]))))
    else:
        relay(sys.argv[1], int(sys.argv[2]))
