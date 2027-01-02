"""Paired operator projections; existing controller methods own every change."""
import asyncio
from collections import Counter
from contextlib import closing
import time

from aiohttp import web

from . import context, knowledge
from . import backend_access, chat, context_control, hub_labels, priorities, self_wake, spawning, storage, telemetry


SCHEDULER_LIMITS = (
    'initial_prefill_chunk_tokens', 'max_concurrent_local', 'max_local_agents', 'max_local_exempt_agents',
    'local_agent_preempt_ratio', 'local_agent_aging_seconds', 'local_agent_min_active_seconds',
    'local_agent_overload_cap', 'local_agent_overload_window_seconds', 'local_agent_overload_prefill_ratio',
    'local_agent_overload_hold_seconds', 'local_agent_min_headroom_bytes')


def connections(db, target=None):
    """Count routes, not messages, addresses, filters or credentials."""
    subs = [row[0] for row in db.execute("""
        SELECT json_extract(body,'$.stream') FROM objects WHERE kind='subscriptions'
        AND COALESCE(json_extract(body,'$.enabled'),1)=1
        AND (? IS NULL OR json_extract(body,'$.target')=?)""", (target, target))]
    streams = set(subs)
    counts = Counter()
    for kind, stream, owner, enabled, ok in db.execute("""
        SELECT json_extract(s.body,'$.kind'),json_extract(s.body,'$.stream'),
               json_extract(s.body,'$.owner'),COALESCE(json_extract(s.body,'$.enabled'),1),
               json_extract(t.body,'$.ok')
        FROM objects s LEFT JOIN objects t ON t.kind='source_status' AND t.id=s.id
        WHERE s.kind='sources'"""):
        if target is not None and stream not in streams and owner != target:
            continue
        counts[kind if kind in ('filesystem', 'telegram', 'timer', 'startup', 'unit_state',
                                'process_exit') else 'other'] += 1
        if not enabled:
            counts['disabled'] += 1
        else:
            counts['healthy' if ok == 1 else 'errors' if ok == 0 else 'unchecked'] += 1
    counts['subscriptions'] = len(subs)
    counts['streams'] = len(streams)
    if target is None:
        counts['outbound'] = db.execute("""SELECT count(*) FROM objects WHERE kind='sinks'
            AND COALESCE(json_extract(body,'$.enabled'),1)=1""").fetchone()[0]
        counts['inboxes'] = db.execute("SELECT count(*) FROM objects WHERE kind='mailboxes'").fetchone()[0]
    sql = "SELECT status,count(*) FROM deliveries WHERE status IN ('pending','uncertain','failed')"
    for status, n in db.execute(sql + (' AND target=?' if target else '') + ' GROUP BY status',
                                (target,) if target else ()):
        counts[status] = n
    return dict(counts)


def context_summary(db, state, agent):
    from .service import _context_guard_threshold
    owner = agent.get('instance') or agent['id']
    record = storage.get(db, 'context_controls', context_control.key(agent, owner)) or {}
    if record.get('instance') != owner and record.get('execution') != owner:
        record = {}
    privacy = (agent.get('definition') or {}).get('privacy') or {}
    return dict(enabled=state['config'].get('context_guard_enabled', True) is not False,
                threshold=telemetry.number(record.get('threshold')) or _context_guard_threshold(state),
                used=telemetry.number(record.get('used')), limit=telemetry.number(record.get('limit')),
                held=record.get('state') in context_control.HELD,
                discard=privacy.get('completed_turns') == 'discard' if privacy else None,
                diagnostics=privacy.get('diagnostics') if type(privacy.get('diagnostics')) is bool else None)


ORIENTATION = 'local:where/am/i.md'


def _orientation(state, identity, agent, change=None):
    directory = (context.identity_directory(state['root'], identity) if identity is not None
                 else state['root'] / 'ephemera' / (agent.get('origin') or agent['id']))
    if not (directory / '.knowledge/where/am/i.md').is_file():
        if change is None:
            return None
        raise ValueError('Orientation unavailable')
    global_tree = state['config'].get('global_tree')
    if change is None:
        leaf = knowledge.read(directory, ORIENTATION, global_tree)
        return {key: leaf[key] for key in ('source', 'revision')}
    revision, source = change['revision'], change['source']
    if not isinstance(revision, str) or not isinstance(source, str):
        raise ValueError('Expected orientation revision and source')
    knowledge.run(directory, 'rewrite', '--print-revision', '--', ORIENTATION, revision, source,
                  global_tree=global_tree)


async def settings(state, ident):
    from . import service
    with closing(storage.reader(state['root'])) as db:
        identity = storage.get(db, 'identities', ident)
        agent = backend_access.bind(db, chat.target(db, ident))
        definition = agent.get('definition') or {}
        station = storage.get(db, 'stations', agent.get('station', '')) or {}
        if identity is None:
            station = (agent.get('options') or {}).get('station') or station
        providers = spawning.effective_allowed_providers(agent)
        info = {
            'persistent': identity is not None,
            'model': agent.get('backend'),
            'station': hub_labels.human_name(station.get('id') or 'Default'),
            'compaction': agent.get('compaction', True),
            'providers': sorted(providers) if providers is not None else None,
            'network': station.get('network') if type(station.get('network')) is bool else None,
            'access': {key: len(station.get(key) or []) for key in (
                'filesystem_roots', 'read_paths', 'knowledge_read', 'knowledge_write', 'forbidden_roots', 'mcp')},
            'agent_tools': sorted(k for k in definition.get('agent_tools', station.get('agent_tools', ['*'])) or []
                                  if isinstance(k, str)),
            'tools': sorted(k for k in station.get('tools') or [] if isinstance(k, str)),
            'servers': sorted(k for k in definition.get('tool_providers') or [] if isinstance(k, str)),
            'models': [],  # Older Hub clients require an array; scheduler routes aren't models.
            'context': context_summary(db, state, agent),
            'connections': connections(db, ident),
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
            info.update(priority=priorities.identity(state['config'], definition),
                        wake=definition.get('self_wake') is True, budget=self_wake.budget(definition),
                        used=self_wake.usage(db, ident, time.time())[0],
                        local_exempt=definition.get('local_agent_exempt') is True,
                        stations=[hub_labels.human_name(s) for s in definition.get('spawn_stations', [])
                                  if isinstance(s, str)])
    info['orientation'] = await asyncio.to_thread(_orientation, state, identity, agent)
    if identity is not None:
        try:
            catalog = await service.runtime(state, 'backends')
        except (ValueError, OSError, TimeoutError):
            info['models_unavailable'] = True
            return info
        if station:
            choices = spawning.backend_catalog(state['config'], agent, {agent['station']: station}, catalog)
            info['delegation'] = [item['id'] for item in choices]
        info['model_limit'] = telemetry.number((catalog.get(info['model']) or {}).get('context'))
    return info


async def status(state, ident):
    from . import service
    with closing(storage.reader(state['root'])) as db:
        agent = chat.target(db, ident)
        owner = agent.get('instance') or agent['id']
        held = context_control.holds(storage.get(db, 'context_controls',
                                                 context_control.key(agent, owner)), owner)
    sample = {}
    if agent.get('driver') != 'external':
        try:
            sample = await asyncio.wait_for(service.runtime(
                state, 'execution-summaries', {'ids': [owner], 'live': True}), 2)
            sample = sample.get(owner, {})
        except (OSError, ValueError, TimeoutError):
            sample = {}
    engine = sample.get('engine_phase')
    phase = sample.get('phase', 'unknown')
    if held:
        phase = 'refreshing_context'
    elif sample.get('benched') and phase in ('idle', 'running', 'queued', 'waiting'):
        phase = 'benched'
    elif phase == 'running' and engine == 'prefill':
        phase = 'prefilling'
    elif phase == 'running' and engine == 'decode':
        phase = 'decoding'
    out = {'phase': phase, 'on_engine': engine in ('prefill', 'decode'), 'engine_phase': engine}
    if phase == 'prefilling' and isinstance(sample.get('prefill_position'), int) and isinstance(sample.get('prefill_total'), int):
        out['prefill_position'] = sample['prefill_position']
        out['prefill_total'] = sample['prefill_total']
    return out


async def apply(state, ident, body):
    from . import service
    action = body['action']
    operation = service.named(body['id'])
    if action == 'wipe':
        from . import wipe
        return await wipe.agent(state, ident, operation)
    with closing(storage.reader(state['root'])) as db:
        identity = storage.get(db, 'identities', ident)
        agent = chat.target(db, ident)
    if action in ('pause', 'resume', 'stop'):
        cascade = action == 'pause' and body.get('children') is True
        if identity is not None:
            await service.control_identity(state, ident, action, operation, hereditary=cascade)
        else:
            await service._control_ephemeral_impl(state, agent, action, operation, agent['parent'], hereditary=cascade)
    elif action == 'orientation':
        await asyncio.to_thread(_orientation, state, identity, agent, body)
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
        snapshot = None if write else await telemetry.snapshot(state)
        result = await telemetry.set_scheduler(state, body) if write else snapshot['scheduler']
        if not write:
            config = state['config']
            try:
                raw = await service.runtime(state, 'scheduler')
            except (ValueError, OSError, TimeoutError):
                raw = {}
            with closing(storage.reader(state['root'])) as db:
                routes = connections(db)
            result = {**result, 'connections': routes,
                      'limits': {key: telemetry.number(raw.get(key)) for key in SCHEDULER_LIMITS},
                      'weights': {k: priorities.for_class(config, k) for k in priorities.CLASSES},
                      'scheduled_weight': priorities.scheduled(config),
                      'queue': {k: snapshot['generation'].get(k) for k in ('queued', 'running')},
                      'memory': {k: snapshot['memory'].get(k) for k in
                                 ('headroom_bytes', 'server_used_bytes', 'server_limit_bytes')},
                      'retention': config.get('ephemeral_retention_seconds'),
                      'source_interval': config.get('poll_seconds'),
                      'local_controls': bool(config.get('dashboard_local_controls')),
                      'default_model': config.get('default_local_backend'),
                      'reserved': config.get('spawn_reserved_backends') or [],
                      'excluded': config.get('spawn_excluded_providers') or []}
    else:
        ident = service.named(request.query['to'])
        result = await apply(state, ident, body) if write else await settings(state, ident)
    return web.json_response(result, headers=chat.HEADERS)
