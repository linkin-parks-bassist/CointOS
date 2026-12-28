"""Paired operator projections; existing controller methods own every change."""
from contextlib import closing
import time

from aiohttp import web

from . import backend_access, chat, hub_labels, self_wake, spawning, storage, telemetry


async def settings(state, ident):
    from . import service
    with closing(storage.reader(state['root'])) as db:
        identity = storage.get(db, 'identities', ident)
        agent = backend_access.bind(db, chat.target(db, ident))
        definition = agent.get('definition') or {}
        station = storage.get(db, 'stations', agent.get('station', '')) or {}
        providers = spawning.effective_allowed_providers(agent)
        info = {
            'persistent': identity is not None,
            'model': agent.get('backend'),
            'station': hub_labels.human_name(station.get('id') or 'Default'),
            'compaction': agent.get('compaction', True),
            'providers': sorted(providers) if providers is not None else None,
            'network': station.get('network') if type(station.get('network')) is bool else None,
            'tools': sorted(k for k in station.get('tools') or [] if isinstance(k, str)),
            'servers': sorted(k for k in definition.get('tool_providers') or [] if isinstance(k, str)),
            'models': [],
        }
        if identity is not None:
            from .dashboard import _schedule_label
            labels = hub_labels.labels(state['root'], 'schedules')
            info['schedules'] = [
                dict(id=s['id'], purpose=hub_labels.schedule_info(s, labels)['purpose'],
                     timing=_schedule_label(s), paused=bool(s.get('paused')))
                for s in storage.objects(db, 'sources')
                if s['id'].startswith('schedule.' + ident + '.') and s.get('owner', ident) == ident
                and (s.get('paused') or s.get('enabled', True))
                and not (storage.get(db, 'cursors', s['id']) or {}).get('finished')]
            history = definition.get('event_history') or {}
            if isinstance(history, dict):
                info['history'] = {k: history[k] for k in ('max_events', 'trim_events')
                                   if type(history.get(k)) is int}
            info.update(wake=definition.get('self_wake') is True, budget=self_wake.budget(definition),
                        used=self_wake.usage(db, ident, time.time())[0],
                        local_exempt=definition.get('local_agent_exempt') is True,
                        stations=[hub_labels.human_name(s) for s in definition.get('spawn_stations', [])
                                  if isinstance(s, str)])
    if identity is not None:
        catalog = await service.runtime(state, 'backends')
        info['models'] = [{'id': item['id'], 'local': item.get('location') == 'local'}
                          for item in spawning.public_backends(catalog, allowed_providers=providers)
                          if info['compaction'] or item.get('location') == 'local']
    return info


async def apply(state, ident, body):
    from . import service
    action = body['action']
    operation = service.named(body['id'])
    with closing(storage.reader(state['root'])) as db:
        identity = storage.get(db, 'identities', ident)
        agent = chat.target(db, ident)
    if action in ('pause', 'resume', 'stop'):
        cascade = action == 'pause' and body.get('children') is True
        if identity is not None:
            await service.control_identity(state, ident, action, operation, hereditary=cascade)
        else:
            await service._control_ephemeral_impl(state, agent, action, operation, agent['parent'], hereditary=cascade)
    elif identity is None:
        raise web.HTTPBadRequest()
    elif action in ('pause_schedule', 'resume_schedule'):
        key = service.named(body['schedule'])
        with closing(storage.reader(state['root'])) as db:
            source = storage.require(db, 'sources', key)
            if (not key.startswith('schedule.' + ident + '.') or source.get('owner', ident) != ident
                    or not (source.get('enabled', True) or source.get('paused'))):
                raise web.HTTPBadRequest()
        service.set_schedule_state(state, key, action)
    elif action == 'delegate':
        text = body['task']
        if not isinstance(text, str) or not text.strip():
            raise web.HTTPBadRequest()
        await service.spawn(state, ident, text, operation, backend=body.get('model') or None)
    elif action == 'wake':
        service.configure_identity_flag(state, ident, {'self_wake': body['enabled'],
                                         'self_wake_per_day': body['budget']}, 'self_wake')
    elif action == 'model':
        async with state['delivery_lock']:
            await service.change_backend(state, ident, {'backend': body['model'], 'id': operation})
    elif action == 'local_exempt':
        await service.configure_local_agent(state, ident, {'local_agent_exempt': body['enabled']})
    else:
        raise web.HTTPBadRequest()
    state.pop('_dashboard_cache', None)
    return {'accepted': True}


async def handle(state, request, route, body):
    from . import service
    if request.method not in ('GET', 'POST'):
        raise web.HTTPMethodNotAllowed(request.method, ['GET', 'POST'])
    write = request.method == 'POST'
    if route == 'scheduler':
        result = (await telemetry.set_scheduler(state, body) if write
                  else (await telemetry.snapshot(state))['scheduler'])
        if not write:
            config = state['config']
            result = {**result, 'retention': config.get('ephemeral_retention_seconds'),
                      'source_interval': config.get('poll_seconds'),
                      'local_controls': bool(config.get('dashboard_local_controls')),
                      'default_model': config.get('default_local_backend'),
                      'reserved': config.get('spawn_reserved_backends') or [],
                      'excluded': config.get('spawn_excluded_providers') or []}
    else:
        ident = service.named(request.query['to'])
        result = await apply(state, ident, body) if write else await settings(state, ident)
    return web.json_response(result, headers=chat.HEADERS)
