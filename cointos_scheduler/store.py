"""Transactional file-backed records and append-only output cursors."""
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid


WAL_JOURNAL_SIZE_LIMIT = 64 * 1024 * 1024


def identifier(prefix):
    return prefix + '_' + uuid.uuid4().hex


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def initialize(root):
    root = Path(root).expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    with contextlib.closing(connect(root, create=True)) as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id));
        CREATE INDEX IF NOT EXISTS requests_admission_status ON records(
          json_extract(body,'$.instance'),json_extract(body,'$.state'),id,json_extract(body,'$.admitted_at'))
          WHERE kind='requests';
        DROP INDEX IF EXISTS requests_admission;
        -- Cross-instance health checks and restart recovery have no instance key.
        CREATE INDEX IF NOT EXISTS requests_live ON records(kind)
          WHERE kind='requests' AND json_extract(body,'$.state') IN ('queued','running');
        -- SQLite appends rowid to the index key, so metric cursors can seek
        -- directly without sorting the (kind,id) primary key.
        CREATE INDEX IF NOT EXISTS metrics_cursor ON records(kind) WHERE kind='metrics';
        CREATE INDEX IF NOT EXISTS metrics_completed_at ON records(kind,json_extract(body,'$.recorded_at'))
          WHERE kind='metrics' AND json_valid(body) AND json_extract(body,'$.state')='complete';
        CREATE INDEX IF NOT EXISTS request_context_expiry ON records(kind,
          COALESCE(json_extract(body,'$.completed_at'),json_extract(body,'$.created_at'),0), id)
          WHERE kind='requests' AND json_extract(body,'$.state') IN ('complete','cancelled')
          AND (json_type(body,'$.context') IS NOT NULL OR json_type(body,'$.history') IS NOT NULL);
        CREATE INDEX IF NOT EXISTS inference_expiry ON records(kind,
          COALESCE(json_extract(body,'$.completed_at'),json_extract(body,'$.last_error_at'),
                   json_extract(body,'$.updated_at'),json_extract(body,'$.started_at'),0), id)
          WHERE kind='inference' AND json_extract(body,'$.state') IN ('complete','failed');
        CREATE INDEX IF NOT EXISTS inference_state ON records(
          json_extract(body,'$.state')) WHERE kind='inference';
        DROP INDEX IF EXISTS instances_active_maintenance;
        DROP INDEX IF EXISTS instances_active_maintenance_v2;
        CREATE INDEX IF NOT EXISTS instances_active_maintenance_v3 ON records(kind,id)
          WHERE kind='instances' AND (
            COALESCE(json_extract(body,'$.state'),'') NOT IN ('stopped','deleted','complete','exhausted','failed')
            OR json_extract(body,'$.retire_pending') IS NOT NULL
            OR (json_extract(body,'$.driver') = 'external' AND json_extract(body,'$.client_pid') IS NOT NULL AND COALESCE(json_extract(body,'$.state'),'') != 'deleted')
            OR (COALESCE(json_extract(body,'$.state'),'') = 'failed' AND json_extract(body,'$.pid') IS NOT NULL)
          );
        CREATE INDEX IF NOT EXISTS instances_local_admission ON records(kind,id)
          WHERE kind='instances' AND (
            json_extract(body,'$.local_admission') IS NOT NULL
            OR json_extract(body,'$.local_event_priority') IS NOT NULL
            OR (
              COALESCE(json_extract(body,'$.state'),'') NOT IN ('deleted','complete','failed','paused','stopped','exhausted')
              AND COALESCE(json_extract(body,'$.exhausted'),0) != 1
            )
          );
        CREATE INDEX IF NOT EXISTS inference_open_by_instance ON records(
          json_extract(body,'$.instance'),json_extract(body,'$.state'))
          WHERE kind='inference' AND json_extract(body,'$.state') IN ('running','paused','uncertain');
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
          kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS events_owner ON events(owner,seq);
        CREATE INDEX IF NOT EXISTS events_kind ON events(kind,seq);
        CREATE INDEX IF NOT EXISTS events_kind_at ON events(kind,at);
        CREATE INDEX IF NOT EXISTS events_owner_kind_seq ON events(owner,kind,seq);
        ''')
    os.chmod(root / 'state.sqlite3', 0o600)
    return root


async def background(operation, *args, **kwargs):
    """Let an in-flight SQLite call finish before releasing its connection or root."""
    work = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.gather(work, return_exceptions=True)
        raise


def reader(root, *, check_same_thread=True):
    """Read an existing store without writer setup or writable database handles."""
    path = (Path(root) / 'state.sqlite3').absolute()
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30, check_same_thread=check_same_thread)
    db.row_factory = sqlite3.Row
    return db


def connect(root, *, create=False):
    path = (Path(root) / 'state.sqlite3').absolute()
    mode = 'rwc' if create else 'rw'
    db = sqlite3.connect(f'{path.as_uri()}?mode={mode}', uri=True, timeout=30)
    if create:  # Journal mode persists across connections.
        db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    # Reclaim oversized WAL allocation when SQLite can reset it. A reader that
    # pins the WAL can still prevent reset; this is not a hard disk-usage cap.
    db.execute(f'PRAGMA journal_size_limit={WAL_JOURNAL_SIZE_LIMIT}')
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


def configure_stream_log(db, enabled):
    """Apply the controller's profile to all writers, including adopted workers."""
    if type(enabled) is not bool:
        raise ValueError('stream_log must be boolean')
    if enabled:
        db.execute('DROP TRIGGER IF EXISTS suppress_stream_log')
    else:
        # Adopted workers can rely on the controller to promote these lifecycle
        # events. Only turn-completed jobs need session.result for collection.
        sql = """CREATE TRIGGER suppress_stream_log BEFORE INSERT ON events
            WHEN NEW.kind='chunk' OR (NEW.kind='output'
              AND coalesce(json_extract(NEW.body,'$.output.type'),'') NOT IN (
                'session.inbox.delivered','session.execution.succeeded','session.idle',
                'session.status','session.error','session.execution.failed')
              AND NOT (json_extract(NEW.body,'$.output.type') IS 'session.result'
                AND EXISTS (SELECT 1 FROM records WHERE kind='instances' AND id=NEW.owner
                    AND json_extract(body,'$.lifetime')='job'
                    AND coalesce(json_extract(body,'$.completion'),'turn')!='explicit'))
              AND json_extract(NEW.body,'$.tool_timing') IS NOT 1)
            BEGIN
              INSERT INTO events(owner,kind,body,at)
              SELECT NEW.owner,'output',json_object('tool_timing',1,'output',json_object(
                'type',json_extract(NEW.body,'$.output.type'),'data',json_object(
                'id',json_extract(NEW.body,'$.output.data.id'),'input',json_object(
                'timeout',json_extract(NEW.body,'$.output.data.input.timeout'))))),NEW.at
              WHERE NEW.kind='output' AND json_extract(NEW.body,'$.output.type') IN
                ('session.tool.called','session.tool.success','session.tool.failed');
              SELECT RAISE(IGNORE);
            END"""
        current = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' "
                             "AND name='suppress_stream_log'").fetchone()
        if current and current[0] == sql:
            return
        db.execute('DROP TRIGGER IF EXISTS suppress_stream_log')
        db.execute(sql)


def get(db, kind, key, default=None):
    row = db.execute('SELECT body FROM records WHERE kind=? AND id=?', (kind, key)).fetchone()
    return json.loads(row['body']) if row else default


def require(db, kind, key):
    value = get(db, kind, key)
    if value is None:
        raise KeyError(f'{kind} {key} not found')
    return value


def put(db, kind, key, value):
    db.execute('INSERT INTO records VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body WHERE records.body IS NOT excluded.body',
               (kind, key, canonical(value)))
    return value


def all_records(db, kind):
    return [json.loads(row['body']) for row in db.execute('SELECT body FROM records WHERE kind=? ORDER BY rowid', (kind,))]


def instance_metadata(db, ident=None):
    """Controller-only projection; retained native-session seeds stay in SQLite."""
    sql = "SELECT json_remove(body, '$.history') FROM records WHERE kind='instances'"
    args = ()
    if ident is not None:
        sql += ' AND id=?'
        args = (ident,)
    return [json.loads(row[0]) for row in db.execute(sql, args)]


ACTIVE_INSTANCE_SQL = (
    "SELECT json_remove(body, '$.history') FROM records "
    "WHERE kind='instances' AND ("
    "  COALESCE(json_extract(body,'$.state'),'') NOT IN ('stopped','deleted','complete','exhausted','failed')"
    "  OR json_extract(body,'$.retire_pending') IS NOT NULL"
    "  OR (json_extract(body,'$.driver') = 'external' AND json_extract(body,'$.client_pid') IS NOT NULL AND COALESCE(json_extract(body,'$.state'),'') != 'deleted')"
    "  OR (COALESCE(json_extract(body,'$.state'),'') = 'failed' AND json_extract(body,'$.pid') IS NOT NULL)"
    ")"
)


def active_instance_metadata(db):
    """Maintenance projection: skips dormant terminal instances via partial index without sorting."""
    rows = db.execute(ACTIVE_INSTANCE_SQL)
    return [json.loads(row[0]) for row in rows]


def require_instance_metadata(db, ident):
    rows = instance_metadata(db, ident)
    if not rows:
        raise KeyError(f'instances {ident} not found')
    return rows[0]


def instance_requests(db, ident, states=None):
    """Read request records for one instance, optionally filtered by state via requests_admission_status."""
    if states is None:
        rows = db.execute(
            "SELECT body FROM records WHERE kind='requests' AND json_extract(body, '$.instance')=? ORDER BY rowid",
            (ident,),
        )
    else:
        states = tuple(states)
        if not states:
            return []
        placeholders = ','.join('?' for _ in states)
        rows = db.execute(
            f"SELECT body FROM records WHERE kind='requests' AND json_extract(body, '$.instance')=? "
            f"AND json_extract(body, '$.state') IN ({placeholders}) ORDER BY rowid",
            (ident, *states),
        )
    return [json.loads(row['body']) for row in rows]


def inference_by_state(db, state):
    """Read inference records in one state without materializing completed history."""
    rows = db.execute(
        "SELECT body FROM records WHERE kind='inference' AND json_extract(body, '$.state')=? ORDER BY rowid",
        (state,),
    )
    return [json.loads(row['body']) for row in rows]


def open_inference_for_instance(db, ident, states=('running', 'paused', 'uncertain')):
    """Read open inference records for one instance via the partial index."""
    states = tuple(states)
    if not states:
        return []
    placeholders = ','.join('?' for _ in states)
    rows = db.execute(
        f"SELECT body FROM records WHERE kind='inference' "
        f"AND json_extract(body, '$.state') IN ('running','paused','uncertain') "
        f"AND json_extract(body, '$.instance')=? "
        f"AND json_extract(body, '$.state') IN ({placeholders})",
        (ident, *states),
    )
    return [json.loads(row['body']) for row in rows]


def request_metadata(db, ident):
    """Read lifecycle fields without copying retained prompts across status polls."""
    rows = db.execute("SELECT json_remove(body, '$.text', '$.context', '$.history') "
                      "FROM records WHERE kind='requests' AND json_extract(body, '$.instance')=? ORDER BY rowid", (ident,))
    return [json.loads(row[0]) for row in rows]


def local_admission_instances(db):
    """Read only live or admission-tagged instances via instances_local_admission."""
    rows = db.execute(
        "SELECT json_remove(body, '$.history') FROM records WHERE kind='instances' AND ("
        "  json_extract(body,'$.local_admission') IS NOT NULL"
        "  OR json_extract(body,'$.local_event_priority') IS NOT NULL"
        "  OR ("
        "    COALESCE(json_extract(body,'$.state'),'') NOT IN ('deleted','complete','failed','paused','stopped','exhausted')"
        "    AND COALESCE(json_extract(body,'$.exhausted'),0) != 1"
        "  )"
        ")"
    )
    return [json.loads(row[0]) for row in rows]


def pending_for_instances(db, instances):
    """Use requests_admission_status for a batch of active instances in one snapshot."""
    keys = list(instances)
    pending = {}
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        marks = ','.join('?' for _ in batch)
        rows = db.execute(
            "SELECT json_remove(body, '$.text', '$.context', '$.history') "
            f"FROM records INDEXED BY requests_admission_status WHERE kind='requests' AND json_extract(body, '$.instance') IN ({marks}) "
            "AND json_extract(body, '$.state') IN ('queued','running','interrupted','failed') ORDER BY rowid",
            batch)
        for row in rows:
            item = json.loads(row[0])
            pending.setdefault(item['instance'], []).append(item)
    return pending


def pending_request_metadata(db, ident):
    return pending_for_instances(db, [ident]).get(ident, [])


def has_terminal_requests(db, ident):
    """Return True when an instance already has any complete or cancelled request."""
    return db.execute(
        "SELECT 1 FROM records WHERE kind='requests' AND json_extract(body, '$.instance')=? "
        "AND json_extract(body, '$.state') IN ('complete','cancelled') LIMIT 1",
        (ident,),
    ).fetchone() is not None


def queued_injections(db, ident):
    """Read only the actor's pending native injections, excluding retained history."""
    rows=db.execute("SELECT body FROM records WHERE kind='requests' "
        "AND json_extract(body,'$.instance')=? AND json_extract(body,'$.state')='queued' "
        "AND (json_extract(body,'$.mode')='inject' OR json_extract(body,'$.wakes_wait')=1) "
        "ORDER BY rowid",(ident,))
    return [json.loads(row[0]) for row in rows]


def emit(db, owner, kind, body):
    cursor = db.execute('INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)', (owner, kind, canonical(body), time.time()))
    return cursor.lastrowid


def events(db, owner=None, after=0, kind=None):
    sql, args = ('SELECT * FROM events WHERE seq>?', [after])
    if owner is not None:
        sql += ' AND owner=?'
        args.append(owner)
    if kind is not None:
        sql += ' AND kind=?'
        args.append(kind)
    return [{'seq': row['seq'], 'owner': row['owner'], 'kind': row['kind'], 'data': json.loads(row['body']), 'at': row['at']}
            for row in db.execute(sql + ' ORDER BY seq', args)]


def replay(db, kind, key, request):
    old = get(db, kind, key)
    if old is not None and old.get('fingerprint') != digest(request):
        raise ValueError('request ID reused with different arguments')
    return old


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(canonical(value) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
