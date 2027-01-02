"""Reclaim terminal instance scratch so scheduler disk use stays bounded.

Every instance keeps a private workspace under ``<root>/instances/<id>``. A
worker writes agent scratch into ``tmp/`` and regenerable tool state into
``cache/``. Those subtrees are never read after the instance reaches a terminal
state, but nothing used to remove them, so a host accumulated 47 GiB of dead
workspace across a few hundred finished sessions.

The retained records (``records`` rows, ``transcript.json`` and ``data/``) are
left in place: this only reclaims the disposable subtrees. A worker that still
holds ``owner.lock`` is never touched, so a concurrent restart cannot lose live
scratch.
"""

import contextlib
import fcntl
import itertools
import os
import shutil
import sqlite3
import time
from pathlib import Path

TERMINAL_STATES = ('stopped', 'deleted', 'exhausted', 'complete')
PRUNABLE_SUBTREES = ('tmp', 'cache')
DEFAULT_GRACE_SECONDS = 3600.0


def _instances(root):
    """Read instance id/state/pid without taking a write lock."""
    database = (Path(root) / 'state.sqlite3').resolve()
    uri = database.as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        rows = db.execute(
            "SELECT id, json_extract(body,'$.state'), json_extract(body,'$.pid'),"
            " json_extract(body,'$.exhausted'), json_extract(body,'$.created_at'),"
            " json_extract(body,'$.inference_blocked')"
            " FROM records WHERE kind='instances'")
        return [dict(zip(('id', 'state', 'pid', 'exhausted', 'created_at', 'inference_blocked'), row))
                for row in rows]
    finally:
        db.close()


def _busy(directory):
    """True when a worker still holds the instance's owner lock."""
    lock = directory / 'owner.lock'
    if not lock.exists():
        return False
    try:
        handle = lock.open('a+')
    except OSError:
        return True
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def _size(path):
    total = 0
    for entry in os.scandir(path):
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                total += _size(entry.path)
            else:
                total += entry.stat(follow_symlinks=False).st_blocks * 512
        except OSError:
            continue
    return total


def prune_terminal_workspaces(root, *, now=None, grace_seconds=DEFAULT_GRACE_SECONDS,
                              apply=True):
    """Remove disposable subtrees of long-terminal instances.

    ``apply=False`` reports what would be removed. Returns a summary with the
    instance ids pruned, subtrees removed and the allocated bytes reclaimed.
    """
    root = Path(root)
    instances_root = root / 'instances'
    now = time.time() if now is None else now
    summary = {'scanned': 0, 'skipped': [], 'pruned': [], 'bytes': 0}
    if not instances_root.is_dir():
        return summary
    for instance in _instances(root):
        ident = instance.get('id')
        if not ident:
            continue
        # A recorded pid is the last worker's, not proof of a live worker; the
        # owner lock below is the authoritative liveness guard.
        if instance.get('state') not in TERMINAL_STATES and not instance.get('exhausted'):
            continue
        if instance.get('inference_blocked'):
            continue
        directory = instances_root / ident
        if directory.is_symlink() or not directory.is_dir():
            continue
        summary['scanned'] += 1
        try:
            last = max(float(instance.get('created_at') or 0), directory.stat().st_mtime)
        except OSError:
            continue
        if now - last < grace_seconds:
            summary['skipped'].append(ident)
            continue
        targets = [directory / name for name in PRUNABLE_SUBTREES
                   if (directory / name).is_dir() and not (directory / name).is_symlink()]
        if not targets:
            continue
        if _busy(directory):
            summary['skipped'].append(ident)
            continue
        removed = 0
        dropped = []
        for target in targets:
            name = target.name
            if target.is_symlink() or not target.is_dir():
                continue
            try:
                if Path(os.path.realpath(target)).parent != Path(os.path.realpath(directory)):
                    continue
            except OSError:
                continue
            try:
                freed = _size(target)
            except OSError:
                # An expired job can disappear during the sweep.
                summary['skipped'].append(ident)
                continue
            if apply:
                shutil.rmtree(target, ignore_errors=True)
                if target.exists():
                    continue
            removed += freed
            dropped.append(name)
        if dropped:
            summary['pruned'].append({'id': ident, 'subtrees': dropped, 'bytes': removed})
            summary['bytes'] += removed
    return summary


DEFAULT_CHUNK_MAX_AGE = 3600.0
DEFAULT_OUTPUT_MAX_AGE = 86400.0
DEFAULT_INFERENCE_MAX_AGE = 86400.0
DEFAULT_REQUEST_CONTEXT_MAX_AGE = 86400.0
DEFAULT_TRANSCRIPT_MAX_AGE = 86400.0
DEFAULT_MAX_NATIVE_EVENTS = 0


def _anchors(db):
    """Requests that still own a live episode or its continuation."""
    anchored = set()
    for row in db.execute(
        "SELECT json_extract(body,'$.request'), json_extract(body,'$.active_request'),"
        " json_extract(body,'$.anchor_request') FROM records WHERE kind IN ('context_episodes','contexts')"
    ):
        for val in row:
            if val:
                anchored.add(val)
    return anchored


def prune_scheduler_db(
    root,
    *,
    now=None,
    chunk_max_age=DEFAULT_CHUNK_MAX_AGE,
    output_max_age=DEFAULT_OUTPUT_MAX_AGE,
    inference_max_age=DEFAULT_INFERENCE_MAX_AGE,
    request_context_max_age=DEFAULT_REQUEST_CONTEXT_MAX_AGE,
    transcript_max_age=DEFAULT_TRANSCRIPT_MAX_AGE,
    max_native_events=DEFAULT_MAX_NATIVE_EVENTS,
    batch_limit=5000,
    apply=True,
):
    """Reclaim old disposable scheduler SQLite rows in small bounded batches.

    Preserves all active instances, active/episode-anchored requests, active
    inference records, and lifecycle events; prunes aged raw ``chunk``/``output``
    rows, aged completed/failed ``inference`` records, aged completed request
    context blobs, already-imported/terminal instance history seeds, stale
    terminal transcript caches, and legacy ``native_events`` dedup keys.
    """
    import json
    from . import store

    root = Path(root)
    db_path = root / 'state.sqlite3'
    if not db_path.is_file():
        return {'chunks': 0, 'outputs': 0, 'inference': 0, 'requests_scrubbed': 0,
                'instances_scrubbed': 0, 'transcripts': 0, 'native_events': 0}
    now = time.time() if now is None else now
    chunk_cutoff = now - chunk_max_age
    output_cutoff = now - output_max_age
    inf_cutoff = now - inference_max_age
    req_cutoff = now - request_context_max_age
    transcript_cutoff = now - transcript_max_age
    summary = {'chunks': 0, 'outputs': 0, 'inference': 0, 'requests_scrubbed': 0,
               'instances_scrubbed': 0, 'transcripts': 0, 'native_events': 0}

    with contextlib.closing(store.reader(root)) as db:
        db.execute('BEGIN')
        chunk_seqs = [
            row[0] for row in db.execute(
                "SELECT seq FROM events WHERE kind='chunk' AND at<? LIMIT ?",
                (chunk_cutoff, batch_limit),
            )
        ]
        output_seqs = [
            row[0] for row in db.execute(
                "SELECT seq FROM events WHERE kind='output' AND at<? LIMIT ?",
                (output_cutoff, batch_limit),
            )
        ]
        inf_ids = [
            row[0] for row in db.execute(
                "SELECT id FROM records WHERE kind='inference' "
                "AND json_extract(body,'$.state') IN ('complete','failed') "
                "AND COALESCE(json_extract(body,'$.completed_at'),"
                "json_extract(body,'$.last_error_at'),"
                "json_extract(body,'$.updated_at'),json_extract(body,'$.started_at'),0)<? ORDER BY COALESCE(json_extract(body,'$.completed_at'),"
                "json_extract(body,'$.last_error_at'),json_extract(body,'$.updated_at'),json_extract(body,'$.started_at'),0) "
                "LIMIT ?",
                (inf_cutoff, min(batch_limit, 500)),
            )
        ]
        candidates = db.execute(
            "SELECT id FROM records WHERE kind='requests' "
            "AND json_extract(body,'$.state') IN ('complete','cancelled') "
            "AND (json_type(body,'$.context') IS NOT NULL OR json_type(body,'$.history') IS NOT NULL) "
            "AND COALESCE(json_extract(body,'$.completed_at'),json_extract(body,'$.created_at'),0)<? "
            "ORDER BY COALESCE(json_extract(body,'$.completed_at'),json_extract(body,'$.created_at'),0)",
            (req_cutoff,),
        )
        # Read anchors only when the expiry index yields a candidate.
        # Stop the indexed walk as soon as the batch is full.
        req_ids = []
        first = candidates.fetchone()
        if first is not None:
            anchored = _anchors(db)
            rows = itertools.chain((first,), candidates)
            req_ids = list(itertools.islice(
                (row[0] for row in rows if row[0] not in anchored), min(batch_limit, 500)))
        candidates.close()
        inst_ids = [
            row[0] for row in db.execute(
                "SELECT id FROM records WHERE kind='instances' "
                "AND json_type(body,'$.history') IS NOT NULL "
                "AND (json_extract(body,'$.history_imported') IS NOT NULL "
                "  OR json_extract(body,'$.state') IN ('deleted','complete','failed')) "
                "LIMIT ?",
                (min(batch_limit, 200),),
            )
        ]
        transcript_ids = [
            row[0] for row in db.execute(
                "SELECT t.id FROM records t LEFT JOIN records i "
                "ON i.kind='instances' AND i.id=t.id "
                "WHERE t.kind='transcripts' AND ("
                "  i.id IS NULL "
                "  OR json_extract(i.body,'$.state')='deleted' "
                "  OR (json_extract(i.body,'$.state') IN ('complete','failed') "
                "      AND COALESCE(json_extract(i.body,'$.created_at'),0)<?)"
                ") LIMIT ?",
                (transcript_cutoff, min(batch_limit, 200)),
            )
        ]
        native_ids = []
        if max_native_events <= 0:
            native_ids = [
                row[0] for row in db.execute(
                    "SELECT id FROM records WHERE kind='native_events' LIMIT ?",
                    (batch_limit,),
                )
            ]
        else:
            native_total = db.execute("SELECT COUNT(*) FROM records WHERE kind='native_events'").fetchone()[0]
            native_excess = max(0, int(native_total) - int(max_native_events))
            if native_excess > 0:
                native_ids = [
                    row[0] for row in db.execute(
                        "SELECT id FROM records WHERE kind='native_events' ORDER BY id LIMIT ?",
                        (min(native_excess, batch_limit),),
                    )
                ]

    summary['chunks'] = len(chunk_seqs)
    summary['outputs'] = len(output_seqs)
    summary['inference'] = len(inf_ids)
    summary['requests_scrubbed'] = len(req_ids)
    summary['instances_scrubbed'] = len(inst_ids)
    summary['transcripts'] = len(transcript_ids)
    summary['native_events'] = len(native_ids)
    if not apply or not any(summary.values()):
        return summary

    def _delete_batched(db, table, col, values, extra_where=''):
        for i in range(0, len(values), 500):
            part = values[i:i + 500]
            placeholders = ','.join('?' for _ in part)
            db.execute(f"DELETE FROM {table} WHERE {extra_where}{col} IN ({placeholders})", part)

    with store.transaction(root) as db:
        if chunk_seqs:
            _delete_batched(db, 'events', 'seq', chunk_seqs)
        if output_seqs:
            _delete_batched(db, 'events', 'seq', output_seqs)
        if inf_ids:
            _delete_batched(db, 'records', 'id', inf_ids, "kind='inference' AND ")
        if req_ids:
            # An episode can be bound between the read snapshot and this lock.
            anchored = _anchors(db)
            req_ids = [key for key in req_ids if key not in anchored]
            summary['requests_scrubbed'] = 0
            for i in range(0, len(req_ids), 200):
                part = req_ids[i:i + 200]
                placeholders = ','.join('?' for _ in part)
                cursor = db.execute(
                    f"UPDATE records SET body=json_remove(body,'$.context','$.history') "
                    f"WHERE kind='requests' AND id IN ({placeholders}) "
                    "AND json_extract(body,'$.state') IN ('complete','cancelled') "
                    "AND COALESCE(json_extract(body,'$.completed_at'),json_extract(body,'$.created_at'),0)<?",
                    (*part, req_cutoff),
                )
                summary['requests_scrubbed'] += cursor.rowcount
        if inst_ids:
            for i in range(0, len(inst_ids), 200):
                part = inst_ids[i:i + 200]
                placeholders = ','.join('?' for _ in part)
                db.execute(
                    f"UPDATE records SET body=json_remove(body,'$.history') "
                    f"WHERE kind='instances' AND id IN ({placeholders})",
                    part,
                )
        if transcript_ids:
            _delete_batched(db, 'records', 'id', transcript_ids, "kind='transcripts' AND ")
        if native_ids:
            _delete_batched(db, 'records', 'id', native_ids, "kind='native_events' AND ")
    return summary


def prune_scheduler_db_all(root, *, now=None, batch_limit=20000, apply=True, vacuum=False):
    """Drain all eligible disposable scheduler DB rows in batches and optionally VACUUM."""
    from . import store

    root = Path(root)
    if apply and (root / 'state.sqlite3').is_file():
        store.initialize(root)
    totals = {'chunks': 0, 'outputs': 0, 'inference': 0, 'requests_scrubbed': 0,
              'instances_scrubbed': 0, 'transcripts': 0, 'native_events': 0, 'passes': 0, 'vacuumed': False}
    now = time.time() if now is None else now
    while True:
        step = prune_scheduler_db(root, now=now, batch_limit=batch_limit, apply=apply)
        totals['passes'] += 1
        for key in ('chunks', 'outputs', 'inference', 'requests_scrubbed',
                    'instances_scrubbed', 'transcripts', 'native_events'):
            totals[key] += step.get(key, 0)
        if not apply or not any(step.values()):
            break
    if apply and vacuum and (root / 'state.sqlite3').is_file():
        conn = store.connect(root)
        try:
            conn.isolation_level = None
            conn.execute('VACUUM')
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            totals['vacuumed'] = True
        finally:
            conn.close()
    return totals


def maintain(root, *, interval=1800.0, db_interval=60.0, state=None, now=None):
    """Throttled hook for the scheduler's maintain loop."""
    state = {} if state is None else state
    now = time.time() if now is None else now
    result = {}
    if now - float(state.get('last_db_prune') or 0) >= db_interval:
        state['last_db_prune'] = now
        result['db'] = prune_scheduler_db(root, now=now)
    if now - float(state.get('last_prune') or 0) >= interval:
        state['last_prune'] = now
        result['workspaces'] = prune_terminal_workspaces(root, now=now)
    return result or None


def recent(root, ids, cutoff):
    # Legacy scheduled ephemera were recorded with completion_mode=turn.
    from . import store
    with contextlib.closing(store.reader(root)) as db:
        result = []
        for ident in ids:
            if not ident or Path(ident).name != ident or ident in ('.', '..'):
                raise ValueError('invalid execution id')
            row = db.execute("""SELECT CASE WHEN json_extract(body,'$.completion_mode')='turn' THEN 'job' ELSE json_extract(body,'$.lifetime') END,json_extract(body,'$.created_at'),
                    json_extract(body,'$.completed_at') FROM records WHERE kind='instances' AND id=?""",
                             (ident,)).fetchone()
            if row and row[0] != 'job':
                raise ValueError('expiry requires ephemeral instances')
            latest = db.execute('SELECT at FROM events WHERE owner=? ORDER BY seq DESC LIMIT 1',
                                (ident,)).fetchone()
            if max((latest[0] if latest else 0), (row[1] or 0) if row else 0, (row[2] or 0) if row else 0) > cutoff:
                result.append(ident)
        return result


def purge(root, ids, *, retired_before=None, wipe=False):
    """Forget retired executions. A busy worker or pending KV retirement retries later."""
    from . import store
    ready = []
    with contextlib.closing(store.reader(root)) as db:
        for ident in ids:
            row = db.execute("""SELECT CASE WHEN json_extract(body,'$.completion_mode')='turn' THEN 'job' ELSE json_extract(body,'$.lifetime') END,json_extract(body,'$.retire_pending'),
                    json_extract(body,'$.state') FROM records WHERE kind='instances' AND id=?""",
                             (ident,)).fetchone()
            folder = root / 'instances' / ident
            if not ident or Path(ident).name != ident or ident in ('.', '..'):
                raise ValueError('invalid execution id')
            if wipe and row:
                from . import processes
                instance = store.require(db, 'instances', ident)
                if (row[1] or row[2] != 'deleted'
                        or processes.alive(instance.get('pid'), instance.get('process_started'))
                        or processes.alive(instance.get('server_pid'))):
                    continue
            elif retired_before is not None:
                from . import processes
                # A newly reserved successor can lack a scheduler record.
                if not row:
                    continue
                if row[0] not in (None, 'persistent') or row[1] or row[2] not in ('stopped', 'deleted'):
                    continue
                stopped = db.execute("""SELECT max(at) FROM events INDEXED BY events_owner_kind_seq WHERE owner=?
                    AND kind IN ('instance.stop','instance.delete')""", (ident,)).fetchone()[0]
                if not stopped or stopped > retired_before:
                    continue
                instance = store.require(db, 'instances', ident)
                if (processes.alive(instance.get('pid'), instance.get('process_started'))
                        or processes.alive(instance.get('server_pid'))
                        or store.instance_requests(db, ident, states=('running','queued','interrupted'))):
                    continue
            elif row and (row[0] != 'job' or row[1] or row[2] not in ('complete','deleted','stopped','exhausted')):
                continue
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                with contextlib.ExitStack() as stack:
                    lock = folder / 'owner.lock'
                    if lock.exists():
                        try:
                            owner = stack.enter_context(lock.open('rb'))
                            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except OSError:
                            continue
                    shutil.rmtree(folder)
            from . import worker
            worker.cleanup_instance_tmpdir(folder)
            ready.append(ident)
    if ready:
        with store.transaction(root) as db:
            db.execute('CREATE TEMP TABLE expired(id TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO expired VALUES(?)', ((i,) for i in ready))
            keys = [(store.digest([i,a]),) for i,a in db.execute("""SELECT json_extract(body,'$.instance'),
                json_extract(body,'$.authority') FROM records WHERE kind='commands'
                AND json_extract(body,'$.instance') IN expired""") if a]
            db.executemany("DELETE FROM records WHERE kind='control_versions' AND id=?",keys)
            db.execute("""DELETE FROM records WHERE kind='compactions' AND json_extract(body,'$.request')
                IN (SELECT id FROM records WHERE kind='requests' AND json_extract(body,'$.instance') IN expired)""")
            db.execute("""CREATE TEMP TABLE expired_inference AS
                SELECT id FROM records WHERE kind='inference'
                AND json_extract(body,'$.instance') IN expired""")
            db.execute("""DELETE FROM records WHERE
                (kind IN ('instances','contexts','context_episodes','transcripts','native_progress',
                          'idle_snapshots') AND id IN expired)
                OR (kind='metrics' AND (id IN expired
                    OR id IN (SELECT id FROM expired_inference)
                    OR json_extract(body,'$.instance') IN expired))
                OR (kind IN ('requests','inference','commands','backend_changes','native_failures','native_yields')
                    AND json_extract(body,'$.instance') IN expired)""")
            db.execute("""DELETE FROM events WHERE owner IN (SELECT id FROM expired)
                OR owner IN (SELECT id FROM expired_inference)""")
    return ready
