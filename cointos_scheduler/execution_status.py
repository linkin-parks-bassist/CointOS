"""Atomic read-only execution status snapshots from the durable runtime store."""
import contextlib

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
