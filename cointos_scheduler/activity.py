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

# Commits arrive with every streamed delta; reconcile at most this often.
RECONCILE_MIN_SECONDS = 1.0
RETRY_MIN_SECONDS = 0.5
RETRY_MAX_SECONDS = 30.0
_TOOL_NAME = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')
_NOT_FOLLOWED = ('stopped', 'deleted', 'complete', 'exhausted')
_DELTA_EVENTS = frozenset({'session.text.delta', 'session.reasoning.delta', 'session.tool.input.delta'})
_TURN_END = ('session.execution.succeeded', 'session.execution.failed', 'session.execution.interrupted', 'session.idle')
_DOING = {
    'session.step.started': 'model',
    'session.reasoning.started': 'thinking',
    'session.reasoning.ended': 'working',
    'session.text.started': 'writing',
    'session.text.ended': 'working',
    'session.step.ended': 'working',
    'session.retry.scheduled': 'retrying',
}


def idle():
    return {'busy': False, 'doing': 'idle', 'tool': None, 'since': None, 'turn_since': None}


def step(state, event, now):
    """Apply one native event to an activity record. Return the new record, or None when nothing changed.

    Only step start establishes model wait. Keep call correlation private to the tracker.
    """
    kind = event.get('type')
    data = event.get('data') or event.get('properties') or {}
    if not isinstance(data, dict):
        return None
    base = {key: value for key, value in (state or idle()).items() if key != 'session'}
    cur = dict(base)

    def start_turn():
        if not cur['busy']:
            cur.update(busy=True, turn_since=now)

    if kind in _TURN_END or (kind == 'session.status' and (data.get('status') or {}).get('type') == 'idle'):
        if not cur['busy'] and cur['doing'] == 'idle':
            return None
        cur = dict(idle(), since=now)
    elif kind == 'session.execution.started':
        cur = dict(idle(), busy=True, doing='working', since=now, turn_since=now)
    elif kind in ('session.tool.input.started', 'session.tool.called', 'session.tool.success', 'session.tool.failed'):
        calls = dict(cur.get('_calls', {}))
        key = data.get('id')
        if not isinstance(key, str):
            key = None
        if kind in ('session.tool.success', 'session.tool.failed'):
            if key not in calls:
                return None
            del calls[key]
        else:
            previous = calls.get(key)
            name = data.get('name')
            if not isinstance(name, str) or not _TOOL_NAME.fullmatch(name):
                name = previous[1] if previous else None
            phase = 'tool' if kind == 'session.tool.called' else 'preparing'
            calls[key] = (phase, name, now)
        start_turn()
        if calls:
            # A parallel call can still be running while another input streams or finishes.
            cur['_calls'] = calls
            phase, name, since = max(calls.values(), key=lambda c: (c[0] == 'tool', c[2]))
            cur.update(doing=phase, tool=name, since=since)
        else:
            cur.pop('_calls', None)
            cur.update(doing='working', tool=None, since=now)
    elif kind in _DOING:
        # A failed stream can abandon a partial tool input without ever calling it.
        if kind in ('session.retry.scheduled', 'session.step.started') and cur.get('_calls'):
            if not any(call[0] == 'tool' for call in cur['_calls'].values()):
                cur.pop('_calls')
        if cur.get('_calls') or (not cur['busy'] and kind.endswith('.ended')):
            return None
        start_turn()
        if cur['doing'] != _DOING[kind] or cur['tool'] is not None:
            cur.update(doing=_DOING[kind], tool=None, since=now)
    else:
        return None
    return None if cur == base else cur


def _targets(root):
    """Running native instances worth following: id -> (server URL, session)."""
    with contextlib.closing(store.reader(root)) as db:
        instances = store.active_instance_metadata(db)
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
        self.last_event_at = {}
        self.tasks = {}
        # Set whenever any instance's activity changes or becomes unknown.
        self.changed = asyncio.Event()
        # Per-stream wakeups, so readers never clear each other's shared event.
        self._subscribers = set()

    def subscribe(self):
        """Register an isolated wakeup event for one activity stream."""
        event = asyncio.Event()
        self._subscribers.add(event)
        return event

    def unsubscribe(self, event):
        self._subscribers.discard(event)

    def _notify(self):
        self.changed.set()
        for event in list(self._subscribers):
            event.set()

    def get(self, ident, session):
        """The activity of an instance's current session, or None if unknown."""
        current = self.state.get(ident)
        if not current or current.get('session') != session:
            return None
        return {key: current[key] for key in idle()}

    def last_activity(self, ident, session):
        """Timestamp of the latest observed session activity, including streamed deltas, or None."""
        stamps = []
        current = self.state.get(ident)
        if current and current.get('session') == session:
            for key in ('since', 'turn_since'):
                value = current.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    stamps.append(float(value))
        recorded = self.last_event_at.get(ident)
        if recorded and recorded[0] == session and isinstance(recorded[1], (int, float)) and not isinstance(recorded[1], bool):
            stamps.append(float(recorded[1]))
        return max(stamps) if stamps else None

    def apply(self, ident, session, event):
        data = event.get('data') or event.get('properties') or {}
        if not isinstance(data, dict) or data.get('sessionID') != session:
            return False
        now = self.clock()
        if event.get('type') in _DELTA_EVENTS:
            self.last_event_at[ident] = (session, now)
            return False
        previous = self.state.get(ident)
        if previous and previous.get('session') != session:
            previous = None
        new = step(previous, event, now)
        if new is None:
            return False
        new['session'] = session
        self.state[ident] = new
        self.last_event_at[ident] = (session, now)
        self._notify()
        return True

    def forget(self, ident):
        self.last_event_at.pop(ident, None)
        if self.state.pop(ident, None) is not None:
            self._notify()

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
                self.reconcile(await store.background(_targets, self.root))
                await dirty.wait()
                await asyncio.sleep(RECONCILE_MIN_SECONDS)
        finally:
            watcher.unsubscribe(dirty)
            tasks = [task for _, task in self.tasks.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.tasks.clear()
