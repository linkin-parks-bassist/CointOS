"""Standalone scheduled ephemeral tasks independent of any persistent identity."""
import asyncio
import contextlib
import json
import time
from . import context as event_context, context_control, priorities, sources, spawning, storage as dbs, backend_access

SCHEDULE_KEYS = ('at', 'daily', 'cron', 'every_seconds')


def _default_local_backend(config, backends):
    preferred = config.get('default_local_backend')
    if preferred and preferred in backends and backends[preferred].get('location') == 'local':
        return preferred
    locals_sorted = sorted(k for k, v in backends.items() if v.get('location') == 'local')
    if locals_sorted:
        return locals_sorted[0]
    raise ValueError('no local backend available; specify backend explicitly')


def create_or_update(service, body, backends):
    if not isinstance(body, dict):
        raise ValueError('scheduled job payload must be a JSON object')
    ident = str(body.get('id') or '').strip()
    if not ident or any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for ch in ident):
        raise ValueError('scheduled job id must be non-empty alphanumeric/._-')
    brief = body.get('brief') or body.get('message')
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError('scheduled job requires brief/message text')
    station_id = body.get('station') or body.get('station_id')
    if not isinstance(station_id, str) or not station_id.strip():
        raise ValueError('scheduled job requires station')
    if sum(key in body for key in SCHEDULE_KEYS) != 1:
        raise ValueError('select exactly one schedule: at, daily, cron or every_seconds')

    backend = body.get('backend') or _default_local_backend(service['config'], backends)
    if backend not in backends:
        raise ValueError('unknown backend: ' + str(backend))
    backend_info = backends[backend]

    notify_identity = body.get('notify_identity') or None
    with dbs.transaction(service['root']) as db:
        station = dbs.require(db, 'stations', station_id)
        station_ap = spawning.effective_allowed_providers(station)
        if not spawning.backend_permitted(backend, backend_info, allowed_providers=station_ap):
            raise ValueError('station provider policy refuses scheduled backend: ' + str(backend))
        if notify_identity:
            dbs.require(db, 'identities', notify_identity)

        source_id = 'schedule.ephemeral.' + ident
        stream_id = 'ephemeral.schedule.' + ident
        source_spec = {
            'id': source_id,
            'kind': 'timer',
            'stream': stream_id,
            'message': brief,
            'enabled': bool(body.get('enabled', True)) and not bool(body.get('paused', False)),
            **{k: body[k] for k in ('at', 'daily', 'cron', 'every_seconds', 'timezone', 'missed', 'public_purpose') if k in body},
        }
        sources.timer(source_spec, None, time.time())

        record = {
            'id': ident,
            'name': body.get('name') or ident,
            'station': station_id,
            'backend': backend,
            'backend_location': backend_info.get('location', 'local'),
            'brief': brief,
            'instructions': body.get('instructions') or f'You are a standalone scheduled ephemeral agent running job {ident}.',
            'notify_identity': notify_identity,
            'enabled': bool(body.get('enabled', True)),
            'paused': bool(body.get('paused', False)),
            'source': source_id,
            'stream': stream_id,
            'subscription': stream_id,
            'schedule': {k: body[k] for k in ('at', 'daily', 'cron', 'every_seconds', 'timezone', 'missed') if k in body},
            'updated_at': time.time(),
        }
        dbs.put(db, 'scheduled_jobs', ident, record)
        dbs.put_generated_stream(db, {
            'id': stream_id,
            'owner': notify_identity or '__standalone__',
            **({'allowed_providers': sorted(station_ap)} if station_ap is not None else {}),
        })
        dbs.put(db, 'subscriptions', stream_id, {
            'id': stream_id,
            'stream': stream_id,
            'target': notify_identity or '__standalone__',
            'action': 'spawn',
            'standalone': True,
            'scheduled_job': ident,
            'enabled': record['enabled'] and not record['paused'],
            'job': {
                'name': record['name'],
                'brief': brief,
                'backend': backend,
                'station_id': station_id,
                'instructions': record['instructions'],
                'notify_identity': notify_identity,
            },
        })
        prior = dbs.get(db, 'sources', source_id)
        if prior is None or any(prior.get(k) != source_spec.get(k) for k in ('at', 'daily', 'cron', 'every_seconds', 'timezone', 'missed')):
            db.execute("DELETE FROM objects WHERE kind IN ('cursors','source_status') AND id=?", (source_id,))
        dbs.put(db, 'sources', source_id, source_spec)
    return record


def set_paused(root, ident, paused):
    with dbs.transaction(root) as db:
        record = dbs.require(db, 'scheduled_jobs', ident)
        record['paused'] = bool(paused)
        record['updated_at'] = time.time()
        dbs.put(db, 'scheduled_jobs', ident, record)
        src = dbs.get(db, 'sources', record['source'])
        if src:
            src['enabled'] = record['enabled'] and not record['paused']
            dbs.put(db, 'sources', record['source'], src)
        sub = dbs.get(db, 'subscriptions', record['subscription'])
        if sub:
            sub['enabled'] = record['enabled'] and not record['paused']
            dbs.put(db, 'subscriptions', record['subscription'], sub)
        if paused:
            db.execute("UPDATE deliveries SET status='cancelled',error='scheduled job paused' WHERE subscription=? AND status='pending'",
                       (record['subscription'],))
    return record


def delete_job(root, ident):
    with dbs.transaction(root) as db:
        record = dbs.require(db, 'scheduled_jobs', ident)
        db.execute("DELETE FROM objects WHERE kind='scheduled_jobs' AND id=?", (ident,))
        db.execute("DELETE FROM objects WHERE kind='sources' AND id=?", (record['source'],))
        db.execute("DELETE FROM objects WHERE kind='subscriptions' AND id=?", (record['subscription'],))
        db.execute("UPDATE deliveries SET status='cancelled',error='scheduled job deleted' WHERE subscription=? AND status='pending'",
                   (record['subscription'],))
    return {'deleted': ident}


def list_jobs(root):
    with contextlib.closing(dbs.reader(root)) as db:
        return dbs.objects(db, 'scheduled_jobs')


async def spawn_standalone(service, job, operation, runtime_fn, execution_fn, station_binding_fn):
    """Spawn a standalone scheduled ephemeral directly against its station and backend."""
    cfg = job.get('configuration')
    if isinstance(cfg, dict):
        unsupported = set(cfg) - {'instructions'}
        if unsupported:
            raise ValueError('spawn_standalone does not support configuration keys: ' + ', '.join(sorted(unsupported)))
    ident = execution_fn(service, 'standalone:' + job['name'] + ':' + operation)
    backends = await runtime_fn(service, 'backends')
    backend_name = job['backend']
    if backend_name not in backends:
        raise ValueError('unknown backend: ' + str(backend_name))
    backend_info = backends[backend_name]
    with contextlib.closing(dbs.reader(service['root'])) as db:
        station = dbs.require(db, 'stations', job['station_id'])
        existing = dbs.get(db, 'ephemera', ident)
    if existing and existing.get('admission') == 'accepted':
        return existing
    station_ap = spawning.effective_allowed_providers(station)
    if not spawning.backend_permitted(backend_name, backend_info, allowed_providers=station_ap):
        raise ValueError('station provider policy refuses backend: ' + str(backend_name))

    folder = service['root'] / 'ephemera' / ident
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    instructions = job.get('instructions') or f"You are a standalone scheduled ephemeral agent running job {job['name']}."
    instructions += '\n\nComplete the requested task and call complete_job with a concise summary when done.'
    compaction = backend_info.get('location', 'local') != 'local'
    definition = {'id': ident, 'context': instructions, 'compaction': compaction}
    if not compaction:
        definition.update(context_control.job_defaults(service['config']))
    request_id = 'job_' + dbs.digest([ident, 'initial'])[:32]
    current = {
        'id': request_id, 'seq': 0, 'stream': 'ephemeral.schedule', 'type': 'scheduled.job',
        'payload': {'job': job['name'], 'brief': job['brief']},
        'publisher': 'scheduler', 'at': time.time(),
    }
    projection = await asyncio.to_thread(event_context.packet, folder, definition, [], current, service['config'].get('global_tree'))
    projection['context']['preserve_native_history'] = compaction
    lineage = [job['notify_identity']] if job.get('notify_identity') else []
    bound = station_binding_fn(service, station, ident, folder / '.knowledge', lineage=lineage)

    provider = backend_info.get('provider') or ('local' if backend_info.get('location') == 'local' else None)
    priority = priorities.scheduled(service.get('config'))
    record = {
        'id': ident, 'origin': ident, 'standalone': True, 'brief': job['brief'],
        'completion': 'turn' if compaction else 'explicit',
        'options': {'priority': priority}, 'compaction': compaction,
        'parent': job.get('notify_identity') or '__standalone__',
        'backend': backend_name, 'backend_location': backend_info.get('location', 'local'),
        'provider': provider,
        'station': station['id'], 'state': 'active', 'admission': 'creating',
        'notify_parent': bool(job.get('notify_identity')), 'parent_knowledge': 'none',
        'request': request_id, 'created_at': time.time(),
    }
    actor = {
        'id': ident, 'identity': '__interactive__', 'execution': ident,
        'ephemeral': True, 'external': True,
        'locality': backend_info.get('location', 'local'),
        'provider': provider, 'directory': station['directory'],
    }
    with dbs.transaction(service['root']) as db:
        from . import names
        taken = {item.get('name', '') for item in dbs.objects(db, 'ephemera') if item.get('name')}
        taken |= {item['id'] for item in dbs.objects(db, 'identities')}
        record['name'] = names.invent(taken)
        backend_access.create(db, ident, station_ap)
        dbs.put(db, 'ephemera', ident, record)
        dbs.put(db, 'actors', ident, actor)
        dbs.put(db, 'subscriptions', 'messages.' + ident, {
            'id': 'messages.' + ident, 'stream': 'agent.messages',
            'type': 'message.sent', 'target': '__standalone__',
            'execution': ident, 'equals': {'payload.to': ident},
        })

    await runtime_fn(service, 'instances', {
        'id': ident, 'backend': backend_name, 'station': bound,
        'compaction': compaction, 'title': f"{record['name']} ({job['name']})",
        'priority': priority,
        'lifetime': 'job', 'completion': record['completion'],
    })
    await runtime_fn(service, f'instances/{ident}/inputs', {
        'id': request_id, **projection, 'text': job['brief'], 'mode': 'inject',
    })
    with dbs.transaction(service['root']) as db:
        record['admission'] = 'accepted'
        dbs.put(db, 'ephemera', ident, record)
    profile = service.get('config', {}).get('viewer_profile')
    if profile and job.get('popup', True):
        import subprocess, sys
        try:
            subprocess.Popen(
                [sys.executable, '-m', 'cointos.trial', 'tui', '--job', ident, '--profile', profile, '--popup', '--if-closed'],
                start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
    return record
