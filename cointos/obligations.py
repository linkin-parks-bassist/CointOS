"""Generic durable obligations and task-watch observation over storage records."""
from collections.abc import Mapping
import contextlib
import time

from . import storage as dbs

OBLIGATIONS_KIND = 'obligations'
TASK_WATCHES_KIND = 'task_watches'
TASK_STREAM = 'agent.tasks'
TERMINAL_STATES = frozenset({'complete', 'failed', 'cancelled', 'deleted'})
MAX_SUCCESSOR_HOPS = 32

_MUTABLE_OBLIGATION_FIELDS = frozenset({'state', 'finished_at', 'updated_at', 'fingerprint'})
_MUTABLE_WATCH_FIELDS = frozenset({
    'state',
    'observed_at',
    'observed_state',
    'observed_summary',
    'resolved_task',
    'terminal_state',
    'event',
    'updated_at',
    'fingerprint',
})


def _require_nonempty_str(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} must be a non-empty string')
    return value


def _require_list(value, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f'{label} must be a list')
    return value


def _fingerprint(record, mutable_fields):
    immutable = {k: v for k, v in record.items() if k not in mutable_fields}
    return dbs.digest(immutable)


def operation_id(watch_id):
    watch_id = _require_nonempty_str(watch_id, 'watch id')
    return 'task-watch:' + watch_id


def list_owned(root, identity, include_finished=False):
    """List durable obligations owned by identity."""
    identity = _require_nonempty_str(identity, 'identity')
    with contextlib.closing(dbs.connect(root)) as db:
        records = [
            record for record in dbs.objects(db, OBLIGATIONS_KIND)
            if record.get('identity') == identity
        ]
    if include_finished:
        return records
    return [record for record in records if record.get('state') != 'finished']


def finish(root, identity, id):
    """Mark an owned obligation finished; idempotent and refuses other owners."""
    identity = _require_nonempty_str(identity, 'identity')
    obligation_id = _require_nonempty_str(id, 'obligation id')
    with dbs.transaction(root) as db:
        record = dbs.require(db, OBLIGATIONS_KIND, obligation_id)
        if record.get('identity') != identity:
            raise ValueError('obligation belongs to another identity')
        if record.get('state') == 'finished':
            return record
        record['state'] = 'finished'
        record['finished_at'] = time.time()
        return dbs.put(db, OBLIGATIONS_KIND, obligation_id, record)


def _normalize_obligation(item, identity):
    if not isinstance(item, Mapping):
        raise ValueError('obligation entry must be a mapping')
    ident = _require_nonempty_str(item.get('id'), 'obligation id')
    if item.get('identity') is not None and item.get('identity') != identity:
        raise ValueError('bundle obligation cannot bind another identity')
    record = dict(item)
    record['id'] = ident
    record['identity'] = identity
    state = record.get('state', 'open')
    _require_nonempty_str(state, 'obligation state')
    record['state'] = state
    record['fingerprint'] = _fingerprint(record, _MUTABLE_OBLIGATION_FIELDS)
    return record


def _normalize_watch(item, identity, *, from_followup=False):
    if not isinstance(item, Mapping):
        raise ValueError('task watch entry must be a mapping')
    ident = _require_nonempty_str(item.get('id'), 'task watch id')
    for owner_key in ('identity', 'parent'):
        if item.get(owner_key) is not None and item.get(owner_key) != identity:
            raise ValueError('bundle task watch cannot bind another identity')
    raw_task = item.get('task') if 'task' in item else item.get('task_id')
    task = _require_nonempty_str(raw_task, 'task watch task')
    record = dict(item)
    record.pop('parent', None)
    record.pop('task_id', None)
    record['id'] = ident
    record['identity'] = identity
    record['task'] = task
    if from_followup and 'source' not in record:
        record['source'] = 'followup'
    record['state'] = 'pending'
    record['fingerprint'] = _fingerprint(record, _MUTABLE_WATCH_FIELDS)
    return record


def _upsert_work_record(db, kind, record, mutable_fields, seen_in_bundle):
    ident = record['id']
    fp = record['fingerprint']
    if ident in seen_in_bundle:
        if seen_in_bundle[ident] != fp:
            raise ValueError(f'duplicate {kind} ID reused with different content: {ident}')
        return dbs.require(db, kind, ident)

    existing = dbs.get(db, kind, ident)
    if existing is not None:
        if existing.get('identity') != record['identity']:
            raise ValueError(f'{kind} ID belongs to another identity: {ident}')
        existing_fp = existing.get('fingerprint') or _fingerprint(existing, mutable_fields)
        if existing_fp != fp:
            raise ValueError(f'{kind} ID reused with different content: {ident}')
        seen_in_bundle[ident] = fp
        return existing

    dbs.put(db, kind, ident, record)
    seen_in_bundle[ident] = fp
    return record


def import_work(db, bundle):
    """Import obligations, task_watches, and followups bound to bundle identity.id."""
    if not isinstance(bundle, Mapping):
        raise ValueError('bundle must be a mapping')
    bundle_identity = bundle.get('identity')
    if not isinstance(bundle_identity, Mapping):
        raise ValueError('bundle identity must be a mapping')
    identity = _require_nonempty_str(bundle_identity.get('id'), 'bundle identity.id')

    raw_obligations = _require_list(bundle.get('obligations'), 'obligations')
    raw_watches = _require_list(bundle.get('task_watches'), 'task_watches')
    raw_followups = _require_list(bundle.get('followups'), 'followups')

    seen_obligations = {}
    imported_obligations = []
    for item in raw_obligations:
        record = _normalize_obligation(item, identity)
        stored = _upsert_work_record(
            db, OBLIGATIONS_KIND, record, _MUTABLE_OBLIGATION_FIELDS, seen_obligations
        )
        imported_obligations.append(stored)

    seen_watches = {}
    imported_watches = []
    for item in raw_watches:
        record = _normalize_watch(item, identity, from_followup=False)
        stored = _upsert_work_record(
            db, TASK_WATCHES_KIND, record, _MUTABLE_WATCH_FIELDS, seen_watches
        )
        imported_watches.append(stored)
    for item in raw_followups:
        record = _normalize_watch(item, identity, from_followup=True)
        stored = _upsert_work_record(
            db, TASK_WATCHES_KIND, record, _MUTABLE_WATCH_FIELDS, seen_watches
        )
        imported_watches.append(stored)

    return {
        'identity': identity,
        'obligations': imported_obligations,
        'task_watches': imported_watches,
    }


async def _resolve_task(task, lookup, *, max_hops=MAX_SUCCESSOR_HOPS):
    current = _require_nonempty_str(task, 'task')
    visited = set()
    while True:
        if current in visited:
            raise ValueError(f'task successor chain is cyclic: {current}')
        if len(visited) >= max_hops:
            raise ValueError(f'task successor chain exceeded limit ({max_hops})')
        visited.add(current)
        status = await lookup(current)
        if not isinstance(status, Mapping):
            raise ValueError('task lookup must return a mapping')
        state = _require_nonempty_str(status.get('state'), 'task state')
        successor = status.get('successor')
        if successor is not None and successor != '':
            if not isinstance(successor, str) or not successor.strip():
                raise ValueError('task successor must be a non-empty string')
            current = successor
            continue
        return current, state, status


async def observe_watches(service, publish, lookup, *, max_hops=MAX_SUCCESSOR_HOPS):
    """Observe pending task watches, follow successor chains, and emit terminal events exact-once."""
    if not callable(publish):
        raise TypeError('publish must be callable')
    if not callable(lookup):
        raise TypeError('lookup must be callable')
    root = service['root'] if isinstance(service, Mapping) else service

    with contextlib.closing(dbs.connect(root)) as db:
        pending = [
            watch for watch in dbs.objects(db, TASK_WATCHES_KIND)
            if watch.get('state') == 'pending'
        ]

    observed_events = []
    first_error = None
    for watch in pending:
        try:
            resolved_task, state, status = await _resolve_task(
                watch['task'], lookup, max_hops=max_hops
            )
        except Exception as error:
            if first_error is None:
                first_error = error
            continue
        if state not in TERMINAL_STATES:
            continue

        parent = _require_nonempty_str(
            watch.get('identity') or watch.get('parent'), 'watch identity'
        )
        watch_id = _require_nonempty_str(watch.get('id'), 'watch id')
        payload = {
            'parent': parent,
            'watch': watch_id,
            'task': resolved_task,
            'origin_task': watch['task'],
            'state': state,
        }
        if watch.get('description'):payload['description']=watch['description']
        if 'summary' in status and status['summary'] is not None:
            payload['summary'] = status['summary']

        with dbs.transaction(root) as db:
            current = dbs.require(db, TASK_WATCHES_KIND, watch_id)
            if current.get('state') != 'pending':
                continue
            if dbs.get(db, 'streams', TASK_STREAM) is None:
                dbs.put(db, 'streams', TASK_STREAM, {'id': TASK_STREAM})
            event = publish(
                db,
                TASK_STREAM,
                'task.' + state,
                payload,
                'system',
                operation_id(watch_id),
            )
            current['state'] = 'observed'
            current['observed_state'] = state
            current['resolved_task'] = resolved_task
            current['observed_at'] = time.time()
            if 'summary' in status and status['summary'] is not None:
                current['observed_summary'] = status['summary']
            if isinstance(event, Mapping) and 'id' in event:
                current['event'] = event['id']
            dbs.put(db, TASK_WATCHES_KIND, watch_id, current)
            observed_events.append(event)

    if first_error is not None:
        raise first_error
    return observed_events
