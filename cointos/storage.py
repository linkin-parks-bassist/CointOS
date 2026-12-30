"""Upper-layer durable state. Runtime persistence is behind its public client."""
import asyncio
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import time
import uuid


def identifier(prefix):
    return prefix + '_' + uuid.uuid4().hex


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def initialize(root):
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    with contextlib.closing(connect(root, create=True)) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS objects(kind TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(kind,id));
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,stream TEXT,
          type TEXT,payload TEXT,publisher TEXT,at REAL,causation TEXT,operation TEXT UNIQUE,fingerprint TEXT);
        CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY,event TEXT,target TEXT,subscription TEXT,
          status TEXT,request TEXT,error TEXT);
        DROP INDEX IF EXISTS idx_deliveries_request;
        CREATE INDEX IF NOT EXISTS idx_delivery_request_id ON deliveries(
          CASE WHEN json_valid(request) AND substr(request,1,1)='{' THEN json_extract(request,'$.id') ELSE request END)
          WHERE request IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_old_probes ON events(at)
          WHERE stream='system.health.probe' AND type='health.probe';
        CREATE TABLE IF NOT EXISTS delivery_acks(delivery TEXT PRIMARY KEY,ack_required INTEGER NOT NULL DEFAULT 0,
          acked_at REAL,ack_execution TEXT,replay INTEGER NOT NULL DEFAULT 0);
        DROP INDEX IF EXISTS idx_ephemera_uninit;
        DROP INDEX IF EXISTS idx_ephemera_creating;
        DROP INDEX IF EXISTS idx_subs_interactive;
        CREATE INDEX IF NOT EXISTS idx_ephemera_uninit_v2 ON objects(COALESCE(json_extract(body, '$.lifecycle_initialized'), 0), id)
          WHERE kind='ephemera' AND COALESCE(json_extract(body, '$.lifecycle_initialized'), 0) = 0;
        CREATE INDEX IF NOT EXISTS idx_ephemera_creating_v2 ON objects(json_extract(body, '$.admission'), id)
          WHERE kind='ephemera' AND json_extract(body, '$.admission')='creating';
        CREATE INDEX IF NOT EXISTS idx_ephemera_external_ppid ON objects(json_extract(body, '$.ppid'))
          WHERE kind='ephemera' AND json_extract(body, '$.driver')='external';
        CREATE INDEX IF NOT EXISTS idx_subs_interactive_v2 ON objects(json_extract(body, '$.target'), id)
          WHERE kind='subscriptions' AND json_extract(body, '$.target')='__interactive__';
        DROP INDEX IF EXISTS idx_subs_stream_enabled;
        CREATE INDEX IF NOT EXISTS idx_subs_stream_enabled_v2 ON objects(COALESCE(json_extract(body, '$.stream'), '*'), id)
          WHERE kind='subscriptions' AND COALESCE(json_extract(body, '$.enabled'), 1) = 1;
        CREATE INDEX IF NOT EXISTS idx_subs_interactive_exec ON objects(json_extract(body, '$.execution'), id)
          WHERE kind='subscriptions' AND json_extract(body, '$.target')='__interactive__'
            AND COALESCE(json_extract(body, '$.enabled'), 1) = 1;
        CREATE INDEX IF NOT EXISTS idx_control_execution ON objects(kind,json_extract(body,'$.execution'))
          WHERE kind='control_intents';
        CREATE INDEX IF NOT EXISTS idx_telegram_unhandled ON objects(kind,json_extract(body,'$.received_at'))
          WHERE kind='telegram_reply_state' AND json_extract(body,'$.handled_at') IS NULL;
        CREATE INDEX IF NOT EXISTS idx_control_intents_pending ON objects(json_extract(body, '$.state'), id)
          WHERE kind='control_intents' AND json_extract(body, '$.state')='pending';
        CREATE INDEX IF NOT EXISTS idx_message_recipient ON events(json_extract(payload,'$.to'),seq)
          WHERE stream='agent.messages';
        CREATE INDEX IF NOT EXISTS idx_telegram_event ON objects(json_extract(body,'$.event_id'))
          WHERE kind='telegram_reply_state';
        CREATE INDEX IF NOT EXISTS idx_events_activity ON events(at,id,publisher);
        CREATE INDEX IF NOT EXISTS idx_delivery_event ON deliveries(event);
        CREATE INDEX IF NOT EXISTS idx_events_stream_seq ON events(stream, seq);
        CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status);
        CREATE INDEX IF NOT EXISTS idx_delivery_recipient ON deliveries(target,status,event,subscription);
        DROP INDEX IF EXISTS idx_deliveries_target_status;
        CREATE INDEX IF NOT EXISTS idx_delivery_acks_unacked ON delivery_acks(ack_required, acked_at);
        ''')
    os.chmod(root / 'events.sqlite3', 0o600)
    return root


def file_revision(path):
    """Cheap invalidation for display and source observers. Missing files force retry."""
    try:
        main = path.stat()
        try:
            wal = path.with_name(path.name + '-wal').stat()
            log = (wal.st_ino, wal.st_mtime_ns, wal.st_size)
        except FileNotFoundError:
            log = None
        return main.st_ino, main.st_mtime_ns, main.st_size, log
    except OSError:
        return None


def reader(root):
    """Read an existing store without writer setup or writable database handles."""
    path = (Path(root) / 'events.sqlite3').absolute()
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def connect(root, *, create=False):
    path = (Path(root) / 'events.sqlite3').absolute()
    mode = 'rwc' if create else 'rw'
    db = sqlite3.connect(f'{path.as_uri()}?mode={mode}', uri=True, timeout=30)
    if create:  # Journal mode persists across connections.
        db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.row_factory = sqlite3.Row
    return db


@contextlib.contextmanager
def transaction(root):
    db = connect(root)
    try:
        db.execute('BEGIN IMMEDIATE')
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


# Linux inotify notifications for committed writes to the upper-layer database.
_IN_MODIFY = 0x00000002
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_Q_OVERFLOW = 0x00004000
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
        _LIBC = libc
    return _LIBC


class CommitWatcher:
    """Wake readers when SQLite commits change the upper-layer database."""

    def __init__(self, root, database_name='events.sqlite3'):
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / database_name
        self._database = None
        self.files = {database_name, database_name + '-wal', database_name + '-journal'}
        self._fd = -1
        self._loop = None
        self._subscribers = set()
        self._closed = False

    @property
    def closed(self):
        return self._closed

    def start(self, loop=None):
        if self._closed:
            raise RuntimeError('commit watcher is closed')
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
        try:
            # A writable descriptor closing is not proof of a commit. Compare
            # versions on one observer connection, without holding a transaction.
            self._database = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=0)
            self._version = self._database.execute('PRAGMA data_version').fetchone()[0]
            self._loop = loop or asyncio.get_running_loop()
            self._loop.add_reader(fd, self._on_readable)
        except BaseException:
            self.close()
            raise
        return self

    def subscribe(self):
        event = asyncio.Event()
        if self._closed:
            event.set()
        else:
            self._subscribers.add(event)
        return event

    def unsubscribe(self, event):
        self._subscribers.discard(event)

    def notify(self):
        for event in list(self._subscribers):
            event.set()

    def _on_readable(self):
        if self._fd < 0:
            return
        dirty = False
        while True:
            try:
                data = os.read(self._fd, 65536)
            except (BlockingIOError, OSError):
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
            try:
                version = self._database.execute('PRAGMA data_version').fetchone()[0]
            except sqlite3.OperationalError:
                # A busy observer must not suppress a real change.
                self.notify()
                return
            if version != self._version:
                self._version = version
                self.notify()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._database is not None:
            self._database.close()
            self._database = None
        fd = self._fd
        self._fd = -1
        if fd >= 0:
            if self._loop is not None and not self._loop.is_closed():
                with contextlib.suppress(Exception):
                    self._loop.remove_reader(fd)
            with contextlib.suppress(OSError):
                os.close(fd)
        self.notify()


def get_watcher(service):
    watcher = service.get('storage_watcher')
    if watcher is None or watcher.closed:
        watcher = CommitWatcher(service['root']).start()
        service['storage_watcher'] = watcher
    return watcher


def close_watcher(service):
    watcher = service.pop('storage_watcher', None)
    if watcher is not None:
        watcher.close()


def get(db, kind, key):
    row = db.execute('SELECT body FROM objects WHERE kind=? AND id=?', (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def require(db, kind, key):
    value = get(db, kind, key)
    if value is None:
        raise KeyError(f'{kind} {key} not found')
    return value


def put(db, kind, key, value):
    if kind in ('identities', 'ephemera'):
        from . import backend_access
        value = backend_access.prepare_record(db, kind, value)
    db.execute('INSERT INTO objects VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body WHERE objects.body IS NOT excluded.body', (kind,key,canonical(value)))
    return value


def put_generated_stream(db, record):
    # Producers rebuild these records, but preemption belongs to the operator.
    existing = get(db, 'streams', record['id']) or {}
    if 'preempt' in existing:
        record = {**record, 'preempt': existing['preempt']}
    return put(db, 'streams', record['id'], record)


def objects(db, kind):
    return [json.loads(row['body']) for row in db.execute('SELECT body FROM objects WHERE kind=?', (kind,))]


def execution_controls(db, ident):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM objects WHERE kind='control_intents' AND json_extract(body,'$.execution')=? ORDER BY rowid",
        (ident,))]


def optional_get(db, kind, key):
    """Standalone attachment and report callers can supply an empty connection."""
    try:
        return get(db, kind, key)
    except sqlite3.OperationalError as error:
        if str(error) != 'no such table: objects':
            raise
        db.execute('CREATE TABLE IF NOT EXISTS objects(kind TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(kind,id))')
        return None


def owned_objects(db, kind, identity=None):
    sql = 'SELECT body FROM objects WHERE kind=?'
    args = [kind]
    if identity is not None:
        sql += " AND json_extract(body,'$.identity')=?"
        args.append(identity)
    try:
        return [json.loads(row[0]) for row in db.execute(sql + ' ORDER BY rowid', args)]
    except sqlite3.OperationalError as error:
        if str(error) != 'no such table: objects':
            raise
        return []


def active_subscriptions_for_stream(db, stream):
    """Return enabled subscriptions matching `stream`, wildcard '*', or unset stream via partial index."""
    if stream == '*':
        rows = db.execute(
            "SELECT body FROM objects WHERE kind='subscriptions' "
            "AND COALESCE(json_extract(body, '$.enabled'), 1) = 1 "
            "AND COALESCE(json_extract(body, '$.stream'), '*') = '*'"
        )
    else:
        rows = db.execute(
            "SELECT body FROM objects WHERE kind='subscriptions' "
            "AND COALESCE(json_extract(body, '$.enabled'), 1) = 1 "
            "AND COALESCE(json_extract(body, '$.stream'), '*') = ? "
            "UNION ALL "
            "SELECT body FROM objects WHERE kind='subscriptions' "
            "AND COALESCE(json_extract(body, '$.enabled'), 1) = 1 "
            "AND COALESCE(json_extract(body, '$.stream'), '*') = '*'",
            (stream,),
        )
    return [json.loads(row['body']) for row in rows]


def active_interactive_subscriptions(db, executions):
    """Return enabled __interactive__ subscriptions for the given execution IDs."""
    exec_list = [e for e in executions if isinstance(e, str) and e]
    if not exec_list:
        return []
    placeholders = ','.join('?' * len(exec_list))
    rows = db.execute(
        "SELECT body FROM objects WHERE kind='subscriptions' "
        "AND json_extract(body, '$.target')='__interactive__' "
        "AND COALESCE(json_extract(body, '$.enabled'), 1) = 1 "
        f"AND json_extract(body, '$.execution') IN ({placeholders})",
        exec_list,
    )
    return [json.loads(row['body']) for row in rows]


def event(row):
    return {'id': row['id'], 'seq': row['seq'], 'stream': row['stream'], 'type': row['type'],
            'payload': json.loads(row['payload']), 'publisher': row['publisher'],
            'at': row['at'], 'causation': row['causation']}


def inbox_events(db, targets, after, subscriptions=()):
    """Fetch addressed messages plus any subscribed streams in sequence order."""
    streams = {s.get('stream') for s in subscriptions}
    if None in streams or '*' in streams:
        return events(db, after=after)
    if streams:
        streams.add('agent.messages')
        marks = ','.join('?' for _ in streams)
        where, args = f'stream IN ({marks})', streams
    else:
        marks = ','.join('?' for _ in targets)
        where, args = f"stream='agent.messages' AND json_extract(payload,'$.to') IN ({marks})", targets
    return [event(row) for row in db.execute(
        f'SELECT * FROM events WHERE seq>? AND {where} ORDER BY seq', (after, *args))]


def events(db, stream=None, after=0):
    sql, args = 'SELECT * FROM events WHERE seq>?', [after]
    if stream:
        sql += ' AND stream=?'
        args.append(stream)
    return [event(row) for row in db.execute(sql + ' ORDER BY seq', args)]
