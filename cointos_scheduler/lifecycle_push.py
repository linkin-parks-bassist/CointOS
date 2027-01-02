"""Immediate durable lifecycle SSE stream backed by SQLite WAL and Linux inotify."""
import asyncio
import contextlib
import ctypes
import hmac
import json
import os
from pathlib import Path
import struct
import sqlite3

from aiohttp import web
from . import store


LIFECYCLE_KINDS = frozenset({
    'native.turn.complete',
    'native.error', 'inference.error', 'inference.failed', 'inference.stalled', 'inference.stall_abort',
    'request.failed', 'instance.configuration_error', 'instance.configuration_refresh',
    'instance.configuration_restored',
    'credential.renewal_needed', 'credential.retry',
    'request.accepted',
    'request.running',
    'request.complete',
    'request.interrupted',
    'request.requeued',
    'request.cancelled',
    'request.exhausted',
    'instance.pause',
    'instance.resume',
    'instance.stop',
    'instance.delete',
    'instance.complete',
    'instance.wait',
    'instance.configuration',
    'instance.backend',
    'backend.fallback',
    'session.rotated',
    'daemon.failed', 'daemon.crash_loop',
    'daemon.died',
    'daemon.ready',
    'context.exhausted',
})

# Linux inotify constants (<sys/inotify.h>)
_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_Q_OVERFLOW = 0x00004000
# CLOSE_WRITE may be only a read connection closing; data_version below
# distinguishes actual committed changes without missing a commit/close race.
_WATCH_MASK = _IN_MODIFY | _IN_CLOSE_WRITE | _IN_MOVED_TO | _IN_CREATE
_EVENT_HEADER = struct.Struct('=iIII')

_LIBC = None


def _libc():
    global _LIBC
    if _LIBC is None:
        libc = ctypes.CDLL('libc.so.6', use_errno=True)
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.inotify_rm_watch.restype = ctypes.c_int
        _LIBC = libc
    return _LIBC


def lifecycle_events(db, after=0, owner=None, kinds=LIFECYCLE_KINDS):
    """Query durable lifecycle events with seq > after, excluding output/token/chunk records."""
    ordered = tuple(sorted(kinds))
    if not ordered:
        return []
    placeholders = ','.join('?' for _ in ordered)
    sql = f'SELECT seq, owner, kind, body, at FROM events WHERE seq > ? AND kind IN ({placeholders})'
    args = [after, *ordered]
    if owner is not None:
        sql += ' AND owner = ?'
        args.append(owner)
    sql += ' ORDER BY seq'
    return [
        {
            'seq': row['seq'],
            'owner': row['owner'],
            'kind': row['kind'],
            'data': json.loads(row['body']),
            'at': row['at'],
        }
        for row in db.execute(sql, args)
    ]


def read_lifecycle_events(root, after=0, owner=None, kinds=LIFECYCLE_KINDS):
    path=Path(root)/'state.sqlite3'
    with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=30)) as db:
        db.row_factory=sqlite3.Row
        return lifecycle_events(db, after=after, owner=owner, kinds=kinds)


def format_sse(event):
    """Encode a durable runtime event as an SSE frame keyed by durable seq."""
    return f"id: {event['seq']}\ndata: {json.dumps(event, separators=(',', ':'), ensure_ascii=False)}\n\n".encode()


class LifecycleWatcher:
    """Watches the SQLite root directory via Linux inotify and coalesces dirty wakes."""

    def __init__(self, root, database_name='state.sqlite3'):
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / database_name
        self.files = {database_name, database_name + '-wal', database_name + '-journal'}
        self._fd = -1
        self._wd = -1
        self._loop = None
        self._subscribers = set()
        self._closed = False
        self._database = None
        self._version = None

    @property
    def closed(self):
        return self._closed

    def start(self, loop=None):
        if self._closed:
            raise RuntimeError('lifecycle watcher is closed')
        if self._fd >= 0:
            return self
        libc = _libc()
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        wd = libc.inotify_add_watch(fd, os.fsencode(self.root), _WATCH_MASK)
        if wd < 0:
            err = ctypes.get_errno()
            os.close(fd)
            raise OSError(err, os.strerror(err))
        self._fd = fd
        self._wd = wd
        self._database=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True)
        self._version=self._database.execute('PRAGMA data_version').fetchone()[0]
        self._loop = loop or asyncio.get_running_loop()
        self._loop.add_reader(self._fd, self._on_readable)
        return self

    def subscribe(self):
        """Register a coalescing dirty-notification event before querying SQLite."""
        event = asyncio.Event()
        if self._closed:
            event.set()
        else:
            self._subscribers.add(event)
        return event

    def unsubscribe(self, event):
        self._subscribers.discard(event)

    def notify(self):
        """Coalesce notifications by setting each subscriber's dirty flag."""
        for event in list(self._subscribers):
            event.set()

    def _on_readable(self):
        if self._fd < 0:
            return
        dirty = False
        while True:
            try:
                data = os.read(self._fd, 65536)
            except BlockingIOError:
                break
            except OSError:
                break
            if not data:
                break
            offset = 0
            total = len(data)
            while offset + _EVENT_HEADER.size <= total:
                _wd, mask, _cookie, name_len = _EVENT_HEADER.unpack_from(data, offset)
                offset += _EVENT_HEADER.size
                raw_name = data[offset:offset + name_len]
                offset += name_len
                if mask & _IN_Q_OVERFLOW:
                    dirty = True
                    continue
                name = raw_name.split(b'\x00', 1)[0].decode('utf-8', 'surrogateescape')
                if not name or name in self.files:
                    dirty = True
        if dirty:
            version=self._database.execute('PRAGMA data_version').fetchone()[0]
            if version!=self._version:
                self._version=version
                self.notify()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._database is not None:self._database.close();self._database=None
        fd = self._fd
        self._fd = -1
        self._wd = -1
        if fd >= 0:
            if self._loop is not None and not self._loop.is_closed():
                with contextlib.suppress(Exception):
                    self._loop.remove_reader(fd)
            with contextlib.suppress(OSError):
                os.close(fd)
        self.notify()


def get_watcher(service):
    watcher = service.get('lifecycle_watcher')
    if watcher is None or watcher.closed:
        watcher = LifecycleWatcher(service['root']).start()
        service['lifecycle_watcher'] = watcher
    return watcher


def close_watcher(service):
    watcher = service.pop('lifecycle_watcher', None)
    if watcher is not None:
        watcher.close()


def _parse_after(request):
    raw = request.query.get('after', request.headers.get('Last-Event-ID', '0'))
    try:
        value = int(raw)
    except (TypeError, ValueError) as error:
        raise ValueError('after cursor must be a non-negative integer') from error
    if value < 0:
        raise ValueError('after cursor must be a non-negative integer')
    return value


async def stream_events(request, service, *, heartbeat_seconds=None, kinds=LIFECYCLE_KINDS):
    """Stream durable lifecycle events over SSE for GET /events?follow=1&channel=lifecycle&after=N."""
    token = service.get('token')
    if token is not None and not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + token):
        raise web.HTTPUnauthorized()
    if request.query.get('follow') != '1':
        raise ValueError('lifecycle stream requires follow=1')
    if request.query.get('channel') != 'lifecycle':
        raise ValueError('unsupported event channel; expected channel=lifecycle')
    after = _parse_after(request)
    owner = request.query.get('owner') or None
    if heartbeat_seconds is None:
        raw_hb = service.get('config', {}).get('heartbeat_seconds', 15.0)
        try:
            heartbeat_seconds = float(raw_hb)
        except (TypeError, ValueError):
            heartbeat_seconds = 15.0
    if not isinstance(heartbeat_seconds, (int, float)) or isinstance(heartbeat_seconds, bool) or heartbeat_seconds <= 0:
        import sys
        print(f'cointos_scheduler.lifecycle_push: ignoring non-positive heartbeat_seconds={heartbeat_seconds!r}; using default 15.0', file=sys.stderr)
        heartbeat_seconds = 15.0

    watcher = get_watcher(service)
    response = web.StreamResponse(headers={
        'Content-Type': 'text/event-stream',
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',
    })
    await response.prepare(request)

    # Subscribe BEFORE the initial SQLite query so commits racing with the read are never missed.
    dirty = watcher.subscribe()
    try:
        # Drain the entire matching tail once per dirty wake. A transport
        # heartbeat alone has no new state to read.
        dirty.set()
        while not service.get('closing') and not watcher.closed:
            if request.transport is None or request.transport.is_closing():
                break
            if dirty.is_set():
                dirty.clear()
                events = read_lifecycle_events(service['root'], after=after, owner=owner, kinds=kinds)
                for event in events:
                    await response.write(format_sse(event))
                    after = event['seq']
            try:
                await asyncio.wait_for(dirty.wait(), timeout=heartbeat_seconds)
            except asyncio.TimeoutError:
                if service.get('closing') or watcher.closed:
                    break
                if request.transport is None or request.transport.is_closing():
                    break
                await response.write(b': heartbeat\n\n')
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        watcher.unsubscribe(dirty)
    return response
