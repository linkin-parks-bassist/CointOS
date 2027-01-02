"""Atomic read-only execution status snapshots from the durable runtime store."""
import contextlib
from collections import Counter
import json
import math

from . import store

TERMINAL_INSTANCE_STATES = ('stopped', 'deleted', 'failed', 'complete')
ACTIVITY_EVENT_KINDS = (
    'output',
    'chunk',
    'native.turn.complete',
    'native.error',
    'request.running',
    'request.complete',
    'request.failed',
    'request.interrupted',
    'request.requeued',
    'request.exhausted',
    'instance.complete',
    'instance.exhausted',
    'context.injected',
    'cache.snapshot.ready',
    'cache.snapshot.interrupted',
)


def _timestamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def _max_timestamp(*values):
    stamps = [ts for ts in (_timestamp(v) for v in values) if ts is not None]
    return max(stamps) if stamps else None


def _latest_activity_event_at(db, ident):
    latest = None
    for kind in ACTIVITY_EVENT_KINDS:
        row = db.execute(
            'SELECT at FROM events WHERE owner=? AND kind=? ORDER BY seq DESC LIMIT 1',
            (ident, kind),
        ).fetchone()
        ts = _timestamp(row[0]) if row else None
        if ts is not None and (latest is None or ts > latest):
            latest = ts
    return latest


@contextlib.contextmanager
def _read_transaction(db):
    started = not db.in_transaction
    if started:
        db.execute('BEGIN DEFERRED')
    try:
        yield db
    finally:
        if started and db.in_transaction:
            db.execute('ROLLBACK')


def derive_phase(instance, requests):
    """Derive execution phase from durable instance and request records only."""
    state = instance.get('state')
    if state in TERMINAL_INSTANCE_STATES:
        return state
    if state == 'exhausted' or instance.get('exhausted'):
        return 'exhausted'
    if state == 'paused':
        return 'paused'
    awakened=instance.get('blocking_wait') and any(
        r['id'] not in instance.get('wait_after_requests',[]) and r.get('admitted_at') for r in requests)
    if instance.get('awaiting_event') and instance.get('blocking_wait') and not awakened:
        return 'waiting'
    request_states = {request.get('state') for request in requests}
    if 'running' in request_states:
        return 'running'
    if 'failed' in request_states:
        return 'failed'
    if 'interrupted' in request_states:
        return 'interrupted'
    if 'queued' in request_states:
        return 'queued'
    if instance.get('awaiting_event'):
        return 'waiting'
    if instance.get('lifetime')=='job' and instance.get('completion', 'turn')!='explicit' and requests and all(r.get('state') in ('complete','cancelled') for r in requests):
        return 'complete'
    return 'idle'


def snapshot(db, ident, authority=None):
    """Return an atomic read-only execution snapshot for an instance."""
    with _read_transaction(db):
        instance = store.require_instance_metadata(db, ident)
        requests = store.request_metadata(db, ident)
        row = db.execute(
            'SELECT COALESCE(MAX(seq), 0) FROM events WHERE owner=?',
            (ident,),
        ).fetchone()
        revision = int(row[0]) if row else 0
        watermark=store.get(db,'control_versions',store.digest([ident,authority])) if authority else None
        native_progress = store.get(db, 'native_progress', ident)
        latest_event_at = _latest_activity_event_at(db, ident)
    request_stamps = [
        req.get(key)
        for req in requests if isinstance(req, dict)
        for key in ('completed_at', 'admitted_at', 'started_at', 'updated_at')
    ]
    last_activity_at = _max_timestamp(
        latest_event_at,
        native_progress.get('at') if isinstance(native_progress, dict) else None,
        instance.get('completed_at'),
        *request_stamps,
    )
    result={
        'instance': {key:value for key,value in instance.items() if key != 'history'},
        'requests': requests,
        'revision': revision,
        'phase': derive_phase(instance, requests),
        'last_activity_at': last_activity_at,
    }
    if authority is not None:result['control_sequence']=(watermark or {}).get('sequence',0)
    return result


def live_last_activity_at(service, ident, status):
    """Combine durable snapshot activity with live in-memory tracker and inference progress."""
    candidates = [status.get('last_activity_at')]
    session = (status.get('instance') or {}).get('session')
    tracker = service.get('activity')
    if tracker is not None and hasattr(tracker, 'last_activity'):
        candidates.append(tracker.last_activity(ident, session))
    act = status.get('activity')
    if isinstance(act, dict):
        candidates.extend((act.get('since'), act.get('turn_since')))
    for metric in (service.get('request_metrics') or {}).values():
        if isinstance(metric, dict) and metric.get('instance') == ident:
            live = metric.get('live')
            if isinstance(live, dict):
                candidates.append(live.get('updated_at'))
    perf = (service.get('instance_performance') or {}).get(ident)
    if isinstance(perf, dict):
        candidates.append(perf.get('updated_at'))
    usage = (service.get('instance_usage') or {}).get(ident)
    if isinstance(usage, dict):
        candidates.append(usage.get('at'))
    return _max_timestamp(*candidates)


def summaries(db, ids, tracker=None, *, live=None):
    """One consistent dashboard read, without prompts, seeds or per-input HTTP calls."""
    result = {}
    with _read_transaction(db):
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            marks = ','.join('?' for _ in batch)
            # Unary + removes the ID column's TEXT affinity. SQLite can then
            # seek the JSON expression index on (instance, state) for each count.
            instances = db.execute(
                "SELECT i.id,json_remove(i.body,'$.history'),"
                "(SELECT COALESCE(MAX(seq),0) FROM events WHERE owner=i.id),"
                "(SELECT count(*) FROM records r INDEXED BY requests_admission_status WHERE r.kind='requests' "
                "AND json_extract(r.body,'$.instance')=+i.id AND json_extract(r.body,'$.state')='complete'),"
                "(SELECT count(*) FROM records r INDEXED BY requests_admission_status WHERE r.kind='requests' "
                "AND json_extract(r.body,'$.instance')=+i.id AND json_extract(r.body,'$.state')='cancelled') "
                f"FROM records i WHERE i.kind='instances' AND i.id IN ({marks})", batch)
            requests = {}
            for owner, state, key, stamp in db.execute(
                    "SELECT json_extract(body,'$.instance'),json_extract(body,'$.state'),id,"
                    "json_extract(body,'$.admitted_at') FROM records INDEXED BY requests_admission_status "
                    f"WHERE kind='requests' AND json_extract(body,'$.instance') IN ({marks}) "
                    "AND json_extract(body,'$.state') IN ('queued','running','interrupted','failed','exhausted')", batch):
                requests.setdefault(owner, []).append({'id': key, 'state': state, 'admitted_at': stamp})
            for ident, body, revision, complete, cancelled in instances:
                instance = json.loads(body)
                inputs = requests.get(ident, [])
                counts = Counter(item['state'] for item in inputs)
                # A blocking wait additionally depends on which historical IDs
                # have been admitted since the baseline was captured.
                if instance.get('blocking_wait') and instance.get('awaiting_event'):
                    inputs = store.request_metadata(db, ident)
                elif not inputs and (complete or cancelled):
                    inputs = [{'state': 'complete' if complete else 'cancelled'}]
                if complete:
                    counts['complete'] = complete
                if cancelled:
                    counts['cancelled'] = cancelled
                result[ident] = {
                    'phase': derive_phase(instance, inputs), 'revision': revision,
                    'instance': {'exhausted': bool(instance.get('exhausted'))},
                    'counts': dict(counts),
                    'running': [item['id'] for item in inputs if item['state'] == 'running'],
                    'activity': tracker.get(ident, instance.get('session')) if tracker else None,
                    **(live(instance) if live else {}),
                }
    return result
