"""Public runtime observations and durable upper-layer control intent.

Runtime status is the single execution authority; local control intents are durable
until converged rather than vetoed by stale caches or transient refusals.
"""
import asyncio
import contextlib
import json
import time
from . import storage as dbs

TERMINAL = {'complete', 'cancelled', 'exhausted', 'failed', 'deleted'}


def record_observation(service, ident, observed):
    """Validate an atomic runtime execution snapshot without persisting a vetoing local cache."""
    if (not isinstance(observed, dict) or type(observed.get('revision')) is not int
            or not isinstance(observed.get('requests'), list)
            or not isinstance(observed.get('instance'), dict)
            or not isinstance(observed.get('phase'), str)):
        raise ValueError('runtime lacks atomic execution status support')
    if observed['instance'].get('id') != ident:
        raise ValueError('runtime status belongs to another execution')
    instance = observed['instance']
    backend = instance.get('backend')
    if backend and instance.get('lifetime') != 'persistent':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            row = db.execute("SELECT json_extract(body,'$.backend') FROM objects "
                             "WHERE kind='ephemera' AND id=?", (ident,)).fetchone()
        if row and row[0] != backend:
            with dbs.transaction(service['root']) as db:
                job = dbs.get(db, 'ephemera', ident)
                if job and job.get('backend') != backend:
                    job.update(backend=backend, backend_location=instance['backend_location'], provider=instance['provider'])
                    if job.get('options'):
                        job['options'].update(backend=backend, backend_location=instance['backend_location'],
                                              backend_fallbacks=instance.get('backend_fallbacks', []))
                    dbs.put(db, 'ephemera', ident, job)
    return observed


async def snapshot(service, ident, api):
    return record_observation(service, ident, await api(service, 'instances/' + ident + '/status'))


def job_view(job, observed):
    phase = observed['phase']
    instance = observed['instance']
    binding = {key:instance[key] for key in ('backend','backend_location','provider') if key in instance}
    return {**job, **binding, 'state': phase, 'state_source': 'runtime', 'runtime_revision': observed['revision'],
            'runtime_status': observed}


def stage_control(db, service, ident, action, operation, identity=None, result=None, after_requests=None):
    if action not in ('pause', 'resume', 'stop', 'delete', 'wait', 'complete'):
        raise ValueError('unsupported execution action')
    if not isinstance(operation, str) or not operation:
        raise ValueError('control needs a stable operation ID')
    if action=='complete' and not isinstance(result,str):
        raise ValueError('job completion needs a result string')
    old = dbs.get(db, 'control_intents', operation)
    if old:
        if any(old[k] != v for k, v in {'execution': ident, 'action': action, 'identity': identity}.items()):
            raise ValueError('control operation reused with different command')
        if old.get('after_requests')!=after_requests:raise ValueError('control wait baseline changed on replay')
        if old.get('result')!=result:
            raise ValueError('control operation reused with different result')
        return old
    prior = dbs.execution_controls(db, ident)
    latest=max(prior,key=lambda row:row.get('sequence',0),default=None)
    if identity is None and latest and latest.get('identity') and latest['state'] in ('pending','applied') and (latest['action'] == 'delete' and action in ('wait', 'complete') or action == 'wait' and latest['action'] in ('pause', 'stop')):
        raise ValueError('explicit parent hold prevents job wait or completion after deletion')
    for earlier in prior:
        if earlier['state'] == 'pending':
            if action in ('wait','complete') and identity is None and earlier.get('identity') and earlier['action']=='resume':
                continue  # preserve a parent resume until runtime ordering reconciles its receipt
            earlier['state'] = 'superseded'
            dbs.put(db, 'control_intents', earlier['id'], earlier)
    intent = {'id': operation, 'execution': ident, 'action': action, 'identity': identity, 'state': 'pending',
              'authority': dbs.digest(str(service['root'])),
              'sequence': max((r.get('sequence', 0) for r in prior), default=0) + 1}
    intent['runtime_id'] = 'control_' + dbs.digest([ident, intent['authority'], operation])
    if after_requests is not None:intent['after_requests']=after_requests
    if action=='complete':intent['result']=result
    return dbs.put(db, 'control_intents', operation, intent)


def _control_payload(intent):
    payload = {'id': intent['runtime_id'], 'action': intent['action']}
    if 'after_requests' in intent:payload['after_requests']=intent['after_requests']
    if intent['action']=='complete':payload['result']=intent['result']
    if intent.get('authority') and intent.get('sequence'):
        payload['authority'] = intent['authority']
        payload['sequence'] = intent['sequence']
    return payload


async def control(service, ident, action, operation, api, identity=None, result=None, after_requests=None):
    lock = service.setdefault('control_locks', {}).setdefault(ident, asyncio.Lock())
    async with lock:
        return await _control(service, ident, action, operation, api, identity, result, after_requests)


async def _control(service, ident, action, operation, api, identity=None, result=None, after_requests=None):
    if action not in ('pause', 'resume', 'stop', 'delete', 'wait', 'complete'):
        raise ValueError('unsupported execution action')
    if not isinstance(operation, str) or not operation:
        raise ValueError('control needs a stable operation ID')
    if action == 'complete' and not isinstance(result, str):
        raise ValueError('job completion needs a result string')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        old = dbs.get(db, 'control_intents', operation)
    if old is not None:
        if any(old[k] != v for k, v in {'execution': ident, 'action': action, 'identity': identity}.items()):
            raise ValueError('control operation reused with different command')
        if old.get('after_requests') != after_requests:
            raise ValueError('control wait baseline changed on replay')
        if old.get('result') != result:
            raise ValueError('control operation reused with different result')
    else:
        with dbs.transaction(service['root']) as db:
            old = stage_control(db, service, ident, action, operation, identity, result, after_requests)
    if old['state'] == 'applied':
        return await snapshot(service, ident, api)
    if old['state'] == 'superseded':
        raise ValueError('control intent has been superseded')
    if not old.get('runtime_id'):
        # A pre-namespace command may already have committed despite a lost ACK.
        observed = record_observation(service, ident, await api(service,
            'instances/' + ident + '/status?authority=' + old['authority']))
        instance = observed['instance']
        desired = {'pause':'paused', 'stop':'stopped', 'delete':'deleted', 'resume':'idle', 'complete':'complete'}.get(action)
        satisfied = instance.get('state') == desired if desired else bool(instance.get('awaiting_event'))
        if action == 'resume':satisfied = instance.get('state') in ('idle', 'running')
        if action == 'complete':satisfied = satisfied and instance.get('result') == old.get('result')
        with dbs.transaction(service['root']) as db:
            old = dbs.require(db, 'control_intents', operation)
            if old['state'] != 'pending':raise ValueError('control intent has been superseded')
            if observed.get('control_sequence', 0) >= old['sequence'] and satisfied:
                old.update(state='applied', runtime_revision=observed['revision'])
                old.pop('error', None);old.pop('last_error_at', None)
                dbs.put(db, 'control_intents', operation, old)
                return observed
            old['runtime_id'] = 'control_' + dbs.digest([ident, old['authority'], operation])
            dbs.put(db, 'control_intents', operation, old)
    try:
        result = await api(service, 'instances/' + ident + '/control', _control_payload(old))
    except Exception as error:
        message = str(error).lower()
        if 'stale control sequence' in message:
            # Runtime owns the watermark. Rebase only the latest still-desired intent.
            try:
                watermark = await api(service, 'instances/' + ident + '/status?authority=' + old['authority'])
            except Exception as watermark_error:
                with dbs.transaction(service['root']) as db:
                    current=dbs.require(db,'control_intents',operation)
                    current.update(error=str(watermark_error),last_error_at=time.time())
                    dbs.put(db,'control_intents',operation,current)
                raise
            with dbs.transaction(service['root']) as db:
                current = dbs.require(db, 'control_intents', operation)
                intents = dbs.execution_controls(db, ident)
                newest = max(r.get('sequence', 0) for r in intents)
                owner = dbs.get(db, 'identities', identity) if identity else None
                desired = {'pause':'paused','resume':'active','stop':'stopped','delete':'deleted'}.get(action)
                superseded = current['state'] != 'pending' or current['sequence'] < newest
                superseded = superseded or bool(owner and desired and owner.get('instance') == ident and owner['state'] != desired)
                if superseded:
                    current['state'] = 'superseded'
                else:
                    current['sequence'] = max(newest, watermark['control_sequence']) + 1
                dbs.put(db, 'control_intents', operation, current)
            if superseded:raise ValueError('control intent has been superseded')
            try:
                result = await api(service, 'instances/' + ident + '/control', _control_payload(current))
            except Exception as retry_error:
                with dbs.transaction(service['root']) as db:
                    latest = dbs.require(db, 'control_intents', operation)
                    latest.update(error=str(retry_error), last_error_at=time.time())
                    dbs.put(db, 'control_intents', operation, latest)
                raise
        elif action == 'resume' and 'exhausted' in message:
            observed = await snapshot(service, ident, api)
            if observed['instance'].get('exhausted') and observed['instance'].get('state') != 'paused':
                with dbs.transaction(service['root']) as db:
                    current = dbs.require(db, 'control_intents', operation)
                    current.update(state='applied', runtime_revision=observed['revision'])
                    current.pop('error', None)
                    current.pop('last_error_at', None)
                    dbs.put(db, 'control_intents', operation, current)
                return observed
            with dbs.transaction(service['root']) as db:
                current = dbs.require(db, 'control_intents', operation)
                current.update(error=str(error), last_error_at=time.time())
                dbs.put(db, 'control_intents', operation, current)
            raise
        elif action == 'delete' and 'instance is deleted' in message:
            observed = await snapshot(service, ident, api)
            with dbs.transaction(service['root']) as db:
                current = dbs.require(db, 'control_intents', operation)
                current.update(state='applied', runtime_revision=observed['revision'])
                current.pop('error', None)
                current.pop('last_error_at', None)
                dbs.put(db, 'control_intents', operation, current)
            return observed
        elif action == 'stop' and ('instance is complete' in message or 'instance is stopped' in message):
            observed = await snapshot(service, ident, api)
            with dbs.transaction(service['root']) as db:
                current = dbs.require(db, 'control_intents', operation)
                current.update(state='applied', runtime_revision=observed['revision'])
                current.pop('error', None)
                current.pop('last_error_at', None)
                dbs.put(db, 'control_intents', operation, current)
            return observed
        else:
            err_text = str(error)
            refuse = 'instance is deleted' in message and action != 'delete'
            now = time.time()
            needs_write = refuse
            if not needs_write:
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    existing = dbs.get(db, 'control_intents', operation)
                needs_write = (
                    existing is None
                    or existing.get('error') != err_text
                    or (now - float(existing.get('last_error_at') or 0)) >= 60.0
                )
            if needs_write:
                with dbs.transaction(service['root']) as db:
                    current = dbs.require(db, 'control_intents', operation)
                    current.update(error=err_text, last_error_at=now)
                    if refuse:
                        current['state'] = 'refused'
                    dbs.put(db, 'control_intents', operation, current)
            raise
    observed = record_observation(service, ident, result['status'])
    with dbs.transaction(service['root']) as db:
        current = dbs.require(db, 'control_intents', operation)
        current.update(state='applied', runtime_revision=observed['revision'])
        current.pop('error', None)
        current.pop('last_error_at', None)
        dbs.put(db, 'control_intents', operation, current)
    return observed


async def reconcile_controls(service, api, *, respect_backoff=False):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        pending = sorted(
            (
                json.loads(row['body'])
                for row in db.execute(
                    "SELECT body FROM objects INDEXED BY idx_control_intents_pending WHERE kind='control_intents' "
                    "AND json_extract(body, '$.state')='pending'"
                )
            ),
            key=lambda r: (r.get('sequence', 0), r['id']),
        )
    backoff = service.setdefault('control_backoff', {})
    now_mono = time.monotonic()
    for intent in pending:
        if respect_backoff:
            entry = backoff.get(intent['id'])
            if entry is not None and now_mono < entry['next_at']:
                continue
        with contextlib.closing(dbs.reader(service['root'])) as db:
            ephemeral = dbs.get(db, 'ephemera', intent['execution'])
        if ephemeral and ephemeral.get('driver') == 'external':
            with dbs.transaction(service['root']) as db:
                current = dbs.require(db, 'control_intents', intent['id'])
                if current['state'] == 'pending':
                    current['state'] = 'refused'
                    current['error'] = 'external interactive sessions have no runtime instance'
                    current['last_error_at'] = time.time()
                    dbs.put(db, 'control_intents', intent['id'], current)
            backoff.pop(intent['id'], None)
            continue
        if intent.get('identity') and intent['action'] == 'resume':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                identity = dbs.get(db, 'identities', intent['identity'])
                actor = dbs.get(db, 'actors', intent['execution'])
            if identity and not (actor or {}).get('ephemeral') and identity.get('instance') != intent['execution']:
                with dbs.transaction(service['root']) as db:
                    current = dbs.require(db, 'control_intents', intent['id'])
                    if current['state'] == 'pending':
                        current.update(state='applied')
                        current.pop('error', None)
                        current.pop('last_error_at', None)
                        dbs.put(db, 'control_intents', intent['id'], current)
                backoff.pop(intent['id'], None)
                continue
        try:
            await control(service, intent['execution'], intent['action'], intent['id'], api, intent.get('identity'), intent.get('result'), intent.get('after_requests'))
            backoff.pop(intent['id'], None)
        except Exception:
            count = backoff.get(intent['id'], {}).get('failures', 0) + 1
            delay = min(1.0 * (2 ** min(count - 1, 6)), 60.0)
            backoff[intent['id']] = {'failures': count, 'next_at': time.monotonic() + delay}
