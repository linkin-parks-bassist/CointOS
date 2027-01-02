"""Atomic read-only execution status snapshots from the durable runtime store."""
import contextlib
from collections import Counter
import json

from . import store

TERMINAL_INSTANCE_STATES = ('stopped', 'deleted', 'failed', 'complete')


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
    result={
        'instance': {key:value for key,value in instance.items() if key != 'history'},
        'requests': requests,
        'revision': revision,
        'phase': derive_phase(instance, requests),
    }
    if authority is not None:result['control_sequence']=(watermark or {}).get('sequence',0)
    return result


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
