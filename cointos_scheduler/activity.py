"""What each native agent is doing right now, held in memory and free of content.

The scheduler follows the event stream of every running native OpenCode server and
keeps only state names, tool names and times: never text, reasoning, tool inputs,
outputs or errors. Nothing is written to the store. A committed store change wakes
reconciliation of which servers to follow, so nothing polls.
"""
import asyncio
import base64
import contextlib
import json
import re
import time

import aiohttp

from . import lifecycle_push, store

RECENT_TOOLS = 5
# Commits arrive with every streamed delta; reconcile at most this often.
RECONCILE_MIN_SECONDS = 1.0
RETRY_MIN_SECONDS = 0.5
RETRY_MAX_SECONDS = 30.0
_TOOL_NAME = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')
_NOT_FOLLOWED = ('stopped', 'deleted', 'complete', 'exhausted')
_TURN_END = ('session.execution.succeeded', 'session.execution.failed', 'session.execution.interrupted', 'session.idle')
_DOING = {
    'session.step.started': 'model',
    'session.reasoning.started': 'thinking',
    'session.reasoning.ended': 'model',
    'session.text.started': 'writing',
    'session.text.ended': 'model',
    'session.tool.success': 'model',
    'session.tool.failed': 'model',
    'session.retry.scheduled': 'retrying',
}


def idle():
    return {'busy': False, 'doing': 'idle', 'tool': None, 'since': None, 'turn_since': None, 'tools': []}


def step(state, event, now):
    """Apply one native event to an activity record. Return the new record, or None when nothing changed.

    `doing` is idle, model (waiting on the model), thinking, writing, tool or retrying.
    """
    kind = event.get('type')
    data = event.get('data') or event.get('properties') or {}
    if not isinstance(data, dict):
        return None
    base = {key: value for key, value in (state or idle()).items() if key != 'session'}
    cur = dict(base, tools=list(base.get('tools') or []))

    def start_turn():
        if not cur['busy']:
            cur.update(busy=True, turn_since=now, tools=[])

    if kind in _TURN_END or (kind == 'session.status' and (data.get('status') or {}).get('type') == 'idle'):
        if not cur['busy'] and cur['doing'] == 'idle':
            return None
        cur.update(busy=False, doing='idle', tool=None, since=now, turn_since=None)
    elif kind == 'session.execution.started':
        cur.update(busy=True, doing='model', tool=None, since=now, turn_since=now, tools=[])
    elif kind == 'session.tool.input.started':
        start_turn()
        name = data.get('name')
        name = name if isinstance(name, str) and _TOOL_NAME.match(name) else None
        cur.update(doing='tool', tool=name, since=now)
        if name:
            cur['tools'] = (cur['tools'] + [name])[-RECENT_TOOLS:]
    elif kind in _DOING:
        start_turn()
        if cur['doing'] != _DOING[kind] or cur['tool'] is not None:
            cur.update(doing=_DOING[kind], tool=None, since=now)
    else:
        return None
    return None if cur == base else cur


def _targets(root):
    """Running native instances worth following: id -> (server URL, session)."""
    with contextlib.closing(store.connect(root)) as db:
        instances = store.instance_metadata(db)
    targets = {}
    for inst in instances:
        if inst.get('driver') == 'external' or inst.get('state') in _NOT_FOLLOWED:
            continue
        url, session = inst.get('server_url'), inst.get('session')
        if isinstance(url, str) and url and isinstance(session, str) and session:
            targets[inst['id']] = (url.rstrip('/'), session)
    return targets


class Tracker:
    """Follows native event streams and answers what each instance is doing."""

    def __init__(self, root, clock=time.time):
        self.root = root
        self.clock = clock
        self.state = {}
        self.tasks = {}
        # Set whenever any instance's activity changes or becomes unknown.
        self.changed = asyncio.Event()

    def get(self, ident, session):
        """The activity of an instance's current session, or None if unknown."""
        current = self.state.get(ident)
        if not current or current.get('session') != session:
            return None
        return {key: value for key, value in current.items() if key != 'session'}

    def apply(self, ident, session, event):
        data = event.get('data') or event.get('properties') or {}
        if not isinstance(data, dict) or data.get('sessionID') != session:
            return False
        previous = self.state.get(ident)
        if previous and previous.get('session') != session:
            previous = None
        new = step(previous, event, self.clock())
        if new is None:
            return False
        new['session'] = session
        self.state[ident] = new
        self.changed.set()
        return True

    def forget(self, ident):
        if self.state.pop(ident, None) is not None:
            self.changed.set()

    async def follow(self, ident, url, session):
        delay = RETRY_MIN_SECONDS
        password_file = self.root / 'instances' / ident / 'password'
        while True:
            try:
                password = await asyncio.to_thread(password_file.read_text)
                auth = base64.b64encode(('opencode:' + password).encode()).decode()
                timeout = aiohttp.ClientTimeout(total=None, sock_connect=5)
                async with aiohttp.ClientSession(timeout=timeout) as http:
                    async with http.get(url + '/api/event', headers={'Authorization': 'Basic ' + auth}) as response:
                        response.raise_for_status()
                        delay = RETRY_MIN_SECONDS
                        buffer = bytearray()
                        async for chunk in response.content.iter_any():
                            buffer += chunk
                            while (end := buffer.find(b'\n')) >= 0:
                                line = bytes(buffer[:end])
                                del buffer[:end + 1]
                                if not line.startswith(b'data:'):
                                    continue
                                try:
                                    event = json.loads(line[5:])
                                except ValueError:
                                    continue
                                if isinstance(event, dict):
                                    self.apply(ident, session, event)
            except asyncio.CancelledError:
                raise
            except Exception:
                # The server may be restarting; the activity is unknown until it streams again.
                pass
            self.forget(ident)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_SECONDS)

    def reconcile(self, targets):
        for ident in list(self.tasks):
            key, task = self.tasks[ident]
            if targets.get(ident) != key:
                task.cancel()
                del self.tasks[ident]
                self.forget(ident)
        for ident, key in targets.items():
            if ident not in self.tasks:
                self.tasks[ident] = (key, asyncio.create_task(self.follow(ident, *key)))

    async def run(self, service):
        watcher = lifecycle_push.get_watcher(service)
        dirty = watcher.subscribe()
        try:
            while not service.get('closing'):
                dirty.clear()
                self.reconcile(await asyncio.to_thread(_targets, self.root))
                await dirty.wait()
                await asyncio.sleep(RECONCILE_MIN_SECONDS)
        finally:
            watcher.unsubscribe(dirty)
            tasks = [task for _, task in self.tasks.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.tasks.clear()
