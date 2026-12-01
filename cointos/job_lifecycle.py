"""Per-job lifecycle stream and once-only parent subscription helpers."""
from . import storage as dbs

_NAME_CHARS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.')


def _named(value, label):
    if not isinstance(value, str) or not value or value in ('.', '..') or any(c not in _NAME_CHARS for c in value):
        raise ValueError(f'{label} must contain letters, digits, dots, underscores or hyphens')
    return value


def job_origin(job):
    if not isinstance(job, dict):
        raise TypeError('job must be a mapping')
    execution = _named(job.get('id'), 'job id')
    origin = job.get('origin')
    return execution if origin is None else _named(origin, 'job origin')


def stream_name(job):
    return 'agent.lifecycle.' + job_origin(job)


def subscription_name(job):
    return 'job.lifecycle.' + job_origin(job)


def operation_id(execution, kind):
    execution = _named(execution, 'execution')
    kind = _named(kind, 'transition kind')
    if kind.startswith('ephemeral.'):
        raise ValueError('transition kind must not include ephemeral. prefix')
    return 'job-lifecycle:' + execution + ':' + kind


def ensure(db, job):
    """Establish the per-job origin lifecycle stream and once-only parent subscription."""
    from .lifecycle import current_job
    origin = job_origin(job)
    execution = job['id']
    parent = _named(job.get('parent'), 'job parent')
    stream = 'agent.lifecycle.' + origin
    subscription = 'job.lifecycle.' + origin

    if dbs.get(db, 'streams', stream) is None:
        dbs.put(db, 'streams', stream, {'id': stream})

    stored = dbs.get(db, 'ephemera', execution)
    origin_record = stored if origin == execution else dbs.get(db, 'ephemera', origin)
    initialized = bool(
        job.get('lifecycle_channel_initialized')
        or (stored and stored.get('lifecycle_channel_initialized'))
        or (origin_record and origin_record.get('lifecycle_channel_initialized'))
    )
    notify_disabled = any(
        rec.get('notify_parent') is False
        for rec in (job, stored, origin_record)
        if isinstance(rec, dict)
    )

    if not initialized and not notify_disabled:
        if dbs.get(db, 'subscriptions', subscription) is None:
            dbs.put(db, 'subscriptions', subscription, {
                'id': subscription,
                'stream': stream,
                'target': parent,
                **({'execution':current_job(db,dbs.require(db,'ephemera',job['parent_job']))['id'],
                    'revive_on_delivery':True} if job.get('parent_job') else {}),
            })

    job['lifecycle_channel_initialized'] = True
    if stored is None:
        dbs.put(db, 'ephemera', execution, job)
    elif not stored.get('lifecycle_channel_initialized'):
        stored['lifecycle_channel_initialized'] = True
        dbs.put(db, 'ephemera', execution, stored)
    if origin_record is not None and not origin_record.get('lifecycle_channel_initialized'):
        current = dbs.get(db, 'ephemera', origin)
        if current is not None:
            current['lifecycle_channel_initialized'] = True
            dbs.put(db, 'ephemera', origin, current)
    return stream


def publish(db, job, kind, publish_tx, details=None):
    """Ensure the job lifecycle channel and publish a single observed transition event."""
    if not callable(publish_tx):
        raise TypeError('publish_tx must be callable')
    kind = _named(kind, 'transition kind')
    if kind.startswith('ephemeral.'):
        raise ValueError('transition kind must not include ephemeral. prefix')
    if details is not None and not isinstance(details, dict):
        raise TypeError('details must be a mapping or None')

    stream = ensure(db, job)
    origin = job_origin(job)
    execution = job['id']
    payload = {
        'parent': job.get('parent_job',job['parent']),
        'job': origin,
        'execution': execution,
        'details': {} if details is None else dict(details),
    }
    revision = details.get('runtime_revision') if details else None
    op = operation_id(execution, kind) + (':' + str(revision) if revision is not None else '')
    return publish_tx(db, stream, 'ephemeral.' + kind, payload, 'runtime', op)
