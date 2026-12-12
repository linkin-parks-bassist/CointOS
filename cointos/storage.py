"""Upper-layer durable state. Runtime persistence is behind its public client."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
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
    with connect(root) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS objects(kind TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(kind,id));
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT UNIQUE,stream TEXT,
          type TEXT,payload TEXT,publisher TEXT,at REAL,causation TEXT,operation TEXT UNIQUE,fingerprint TEXT);
        CREATE TABLE IF NOT EXISTS deliveries(id TEXT PRIMARY KEY,event TEXT,target TEXT,subscription TEXT,
          status TEXT,request TEXT,error TEXT);
        CREATE INDEX IF NOT EXISTS idx_deliveries_request ON deliveries(request);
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
        CREATE INDEX IF NOT EXISTS idx_control_intents_pending ON objects(json_extract(body, '$.state'), id)
          WHERE kind='control_intents' AND json_extract(body, '$.state')='pending';
        CREATE INDEX IF NOT EXISTS idx_events_stream_seq ON events(stream, seq);
        CREATE INDEX IF NOT EXISTS idx_deliveries_status ON deliveries(status);
        CREATE INDEX IF NOT EXISTS idx_deliveries_target_status ON deliveries(target, status);
        CREATE INDEX IF NOT EXISTS idx_delivery_acks_unacked ON delivery_acks(ack_required, acked_at);
        ''')
    os.chmod(root / 'events.sqlite3', 0o600)
    return root


def connect(root):
    db = sqlite3.connect(Path(root) / 'events.sqlite3', timeout=30)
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


def get(db, kind, key):
    row = db.execute('SELECT body FROM objects WHERE kind=? AND id=?', (kind, key)).fetchone()
    return json.loads(row['body']) if row else None


def require(db, kind, key):
    value = get(db, kind, key)
    if value is None:
        raise KeyError(f'{kind} {key} not found')
    return value


def put(db, kind, key, value):
    if kind in ('identities', 'ephemera'):
        from . import backend_access
        value = backend_access.prepare_record(db, kind, value)
    db.execute('INSERT INTO objects VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body', (kind,key,canonical(value)))
    return value


def objects(db, kind):
    return [json.loads(row['body']) for row in db.execute('SELECT body FROM objects WHERE kind=?', (kind,))]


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


def events(db, stream=None, after=0):
    sql, args = 'SELECT * FROM events WHERE seq>?', [after]
    if stream:
        sql += ' AND stream=?'
        args.append(stream)
    return [event(row) for row in db.execute(sql + ' ORDER BY seq', args)]
