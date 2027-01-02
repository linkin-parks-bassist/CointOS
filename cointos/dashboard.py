"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
from pathlib import Path
import json
import math
import os
import re
import time

import aiohttp
from aiohttp import web

from . import storage as dbs, telemetry, hub_labels, context_control

_TERMINAL_CONTROLS = {'applied', 'completed', 'done', 'cancelled', 'refused'}
_TERMINAL_JOB_PHASES = {'complete', 'failed', 'deleted', 'cancelled', 'stopped'}
_TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens')
_METRIC_KEYS = ('requests', 'completed', 'failed', 'uncertain', 'queued',
                'wall_seconds_avg', 'first_output_seconds_avg', 'cache_reuse_ratio',
                'generation_tps_avg', 'prefill_tps_ewma', 'generation_tps_ewma')
_GRANT_KEYS = {'scope', 'mode', 'path', 'access', 'read', 'write', 'execute'}
_COUNT_KEYS = ('queued', 'running', 'completed', 'failed')
# Event-log tail scanned for activity and alerts; preserve receipt order across clock changes.
_EVENT_TAIL = 5000
_ALERT_WINDOW_SECONDS = 3600
_STREAM_RETRY_MIN = 0.5
_STREAM_RETRY_MAX = 30.0
_ALERT_MARKERS = ('fail', 'died', 'exhausted', 'unresponsive', 'wedge', 'stall', 'stuck', 'broken',
                  'storm', 'pressure', 'memory.high', 'refusal', 'expired', 'hanging', 'push_lag', 'error')
_ROUTINE_EVENT_TYPES = frozenset({
    'context.refreshed',
    'execution.request.requeued',
    'ephemeral.requeued',
})


def _str_list(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def _station_grants(station, station_id):
    station = station or {}
    grants = station.get('grants', [])
    if isinstance(grants, dict):
        grants = {key: value for key, value in grants.items()
                  if key in _GRANT_KEYS and type(value) in (str, int, float, bool)}
    else:
        grants = [item if isinstance(item, str) else
                  {key: value for key, value in item.items()
                   if key in _GRANT_KEYS and type(value) in (str, int, float, bool)}
                  for item in grants if isinstance(item, (str, dict))]
    network = station.get('network')
    if not isinstance(network, (bool, str)):
        network = _str_list(network) if isinstance(network, (list, tuple)) else None
    return {
        'id': station_id, 'directory': station.get('directory'),
        'read_paths': _str_list(station.get('read_paths')),
        'write_paths': _str_list(station.get('write_paths')),
        'knowledge': bool(station) and station.get('knowledge', True),
        'mcp_servers': sorted(station.get('mcp', {})),
        'commands': _str_list(station.get('commands')),
        'network': network, 'grants': grants,
    }


def _metric_group(group):
    """Select public fields from the runtime's already numeric-only metrics contract."""
    group = group if isinstance(group, dict) else {}
    tokens = group.get('tokens') if isinstance(group.get('tokens'), dict) else {}
    return {**{key: telemetry.number(group.get(key)) for key in _METRIC_KEYS},
            'tokens': {bucket: {key: telemetry.number((tokens.get(bucket) or {}).get(key)) for key in _TOKEN_KEYS}
                       for bucket in ('total', 'latest')}}


def _metrics(raw):
    if not raw or not raw.get('totals', {}).get('requests'):
        return {'available': False, 'status': 'unavailable', 'totals': None, 'instances': {}}
    return {'available': True, 'status': 'available', 'totals': _metric_group(raw['totals']),
            'instances': {ident: {'instance': ident, 'backend': group.get('backend') if isinstance(group.get('backend'), str) else None,
                                  'location': group.get('location') if group.get('location') in ('local', 'hosted') else None,
                                  **_metric_group(group)}
                          for ident, group in raw.get('instances', {}).items()
                          if isinstance(ident, str) and isinstance(group, dict)}}


def _merge_instance_telemetry(input_counts, live):
    entry = {key: telemetry.number(input_counts.get(key)) for key in _COUNT_KEYS} if isinstance(input_counts, dict) else dict.fromkeys(_COUNT_KEYS)
    if isinstance(live, dict):
        for key in ('queued', 'running'):
            if entry.get(key) is None and live.get(key) is not None:
                entry[key] = telemetry.number(live.get(key))
        entry['active'] = live.get('active') is True
        for key in telemetry._INSTANCE_NUMS:
            if key not in _COUNT_KEYS:
                entry[key] = telemetry.number(live.get(key))
    return entry


def _schedule_label(source):
    zone = source.get('timezone')
    zone = zone if isinstance(zone, str) and zone else 'UTC'
    if zone == 'Australia/Sydney':
        zone = 'Sydney time'
    if isinstance(source.get('daily'), str):
        match = re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)', source['daily'])
        if not match:
            return 'Schedule needs correction'
        return f"Daily at {hub_labels.clock(*map(int, match.groups()))} {zone}"
    if isinstance(source.get('cron'), str):
        return f"{hub_labels.recurrence(source['cron'])} {zone}"
    interval = source.get('every_seconds')
    if type(interval) in (int, float) and interval > 0 and math.isfinite(interval):
        for scale, unit in ((86400, 'day'), (3600, 'hour'), (60, 'minute')):
            if interval % scale == 0:
                count = int(interval / scale)
                return f'Every {unit}' if count == 1 else f'Every {count} {unit}s'
        return 'Every second' if interval == 1 else f'Every {interval} seconds'
    return 'One-time' if 'at' in source else 'Timer'


def _schedule_views(sources, cursors, overrides=None):
    schedules = []
    for source in sources:
        if source.get('kind') != 'timer' and not any(key in source for key in ('cron', 'daily', 'every_seconds', 'at')):
            continue
        cursor = cursors.get(source['id'], {})
        due = cursor.get('next', source.get('next_due')) if isinstance(cursor, dict) else None
        finished = isinstance(cursor, dict) and cursor.get('finished') is True
        schedules.append({
            **hub_labels.schedule_info(source, overrides or {}),
            'id': source['id'], 'kind': source.get('kind', 'timer'),
            'enabled': source.get('enabled', True),
            'label': _schedule_label(source),
            'cron': source.get('cron') if isinstance(source.get('cron'), str) else None,
            'timezone': source.get('timezone') if isinstance(source.get('timezone'), str) else None,
            'next_due': due if type(due) in (int, float) and math.isfinite(due) else None,
            'finished': finished,
        })
    return schedules


def _event_views(tail, now):
    """Derive recent events, probe liveness, per-subject activity and alert counts from the log tail."""
    recent, last_active, alerts, last_probe = [], {}, {}, None
    for row in tail:
        kind, at = row['type'], telemetry.number(row['at'])
        if at is None or not isinstance(kind, str):
            continue
        if kind == 'health.probe':
            last_probe = max(last_probe or at, at)
            continue
        for subject in (row['subject'], row['execution']):
            if isinstance(subject, str) and subject:
                last_active[subject] = max(last_active.get(subject, at), at)
        if len(recent) < 30:
            publisher = row['publisher'] if isinstance(row['publisher'], str) else None
            subject = next((value for value in (row['subject'], row['execution'])
                            if isinstance(value, str) and value), None)
            recent.append({'id': row['id'], 'type': kind, 'at': at, 'publisher': publisher, 'subject': subject})
        if (kind not in _ROUTINE_EVENT_TYPES and now - at <= _ALERT_WINDOW_SECONDS
                and any(marker in kind for marker in _ALERT_MARKERS)):
            entry = alerts.setdefault(kind, {'type': kind, 'count': 0, 'last_at': at})
            entry['count'] += 1
            entry['last_at'] = max(entry['last_at'], at)
    return (recent, last_probe, last_active,
            sorted(alerts.values(), key=lambda item: item['last_at'], reverse=True))


def _latest_activity(last_active, *keys):
    times = [last_active[key] for key in keys if isinstance(key, str) and key in last_active]
    return max(times) if times else None


async def _runtime_get(service, runtime, action):
    try:
        return await asyncio.wait_for(runtime(service, action),timeout=1.2)
    except Exception:
        # Runtime absence is unknown; error bodies may contain private provider details.
        return None


_ACTIVITY_DOING = frozenset({'idle', 'working', 'model', 'thinking', 'writing', 'preparing', 'tool', 'retrying'})
_TOOL_NAME = re.compile(r'^[A-Za-z0-9_.:-]{1,64}$')


def _activity_view(raw):
    """Whitelist the scheduler's content-free account of what a native agent is doing."""
    if not isinstance(raw, dict) or raw.get('doing') not in _ACTIVITY_DOING:
        return None
    def when(value):
        return telemetry.number(value)
    def tool(value):
        return value if isinstance(value, str) and _TOOL_NAME.match(value) else None
    return {'busy': raw.get('busy') is True, 'doing': raw['doing'], 'tool': tool(raw.get('tool')),
            'since': when(raw.get('since')), 'turn_since': when(raw.get('turn_since'))}


def _text(value, limit=200):
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def _project_execution(subject, status, backends):
    status = status if isinstance(status, dict) else {}
    backend = subject.get('backend')
    inputs=status.get('requests',[])
    counts=Counter(item.get('state') for item in inputs if isinstance(item,dict))
    return {'input_counts':{label:counts[key] if isinstance(status.get('requests'),list) else None for label,key in (('queued','queued'),('running','running'),('completed','complete'),('failed','failed'))},'desired_phase': subject.get('state', 'unknown'),
            'actual_phase': status.get('phase', 'unknown'), 'runtime_revision': status.get('revision'),
            'exhausted': bool(status.get('instance', {}).get('exhausted')),
            'backend': backend, 'locality': backends.get(backend, {}).get('location', 'unknown'),
            'activity': _activity_view(status.get('activity')),
            '_running': [item['id'] for item in inputs if isinstance(item, dict) and item.get('state') == 'running' and _text(item.get('id'))]
            if isinstance(inputs, list) else []}


def _external_phase(subject):
    state = subject.get('state', 'unknown')
    if state != 'active':
        return state
    pid = subject.get('_pid')
    if isinstance(pid, int) and pid > 0:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return 'complete'
        except PermissionError:
            return 'active'
    return 'active'


async def _execution_view(service, runtime, subject, execution_id, backends, sem=None, summaries=None):
    if subject.get('_driver') == 'external':
        return _project_execution(subject, {'phase': _external_phase(subject)}, backends)
    cached_phase = subject.get('_cached_phase')
    if cached_phase is not None and subject.get('state') in _TERMINAL_JOB_PHASES:
        return {
            'input_counts': subject.get('_cached_counts'),
            'desired_phase': subject.get('state', 'unknown'),
            'actual_phase': cached_phase,
            'runtime_revision': subject.get('_cached_revision'),
            'exhausted': bool(subject.get('_cached_exhausted')),
            'backend': subject.get('backend'),
            'locality': backends.get(subject.get('backend'), {}).get('location', 'unknown'),
            'activity': None, '_running': [],
        }
    if summaries is not None:
        status = summaries.get(execution_id) or {}
        view = _project_execution(subject, status, backends)
        counts = status.get('counts')
        if isinstance(counts, dict):
            view['input_counts'] = {key: counts.get('complete' if key == 'completed' else key, 0)
                                    for key in _COUNT_KEYS}
            view['_running'] = [key for key in status.get('running', []) if _text(key)]
        return view
    if sem is not None:
        async with sem:
            status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    else:
        status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    return _project_execution(subject, status, backends)


async def snapshot(service, runtime, *, fresh=False):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    now_mono = time.monotonic()
    cached = service.get('_dashboard_cache')
    if not fresh and cached and (now_mono - cached[0]) < 2.0:
        return cached[1]
    lock = service.setdefault('_dashboard_lock', asyncio.Lock())
    async with lock:
        now_mono = time.monotonic()
        cached = service.get('_dashboard_cache')
        if not fresh and cached and (now_mono - cached[0]) < 2.0:
            return cached[1]
        result = await _build_snapshot(service, runtime)
        service['_dashboard_cache'] = (time.monotonic(), result)
        return result


def _turn_triggers(service, running):
    """Name the event behind each running request: its type, publisher, stream and job, never its content."""
    if not running:
        return {}
    marks = ','.join('?' for _ in running)
    req_id_expr = (
        "CASE WHEN json_valid(d.request) AND substr(d.request,1,1)='{' "
        "THEN json_extract(d.request,'$.id') ELSE d.request END"
    )
    with contextlib.closing(dbs.reader(service['root'])) as db:
        rows = db.execute(
            f'SELECT {req_id_expr} AS request_id, e.type, e.publisher, e.stream, '
            "CASE WHEN json_valid(e.payload) THEN json_extract(e.payload, '$.job') END AS job "
            f'FROM deliveries d JOIN events e ON e.id = d.event WHERE d.request IS NOT NULL AND '
            f'{req_id_expr} IN ({marks}) ORDER BY e.seq',
            list(running)).fetchall()
    triggers = {}
    for row in rows:
        owner = running.get(row['request_id'])
        if owner is not None:
            triggers[owner] = {'type': _text(row['type']), 'from': _text(row['publisher']),
                               'stream': _text(row['stream']), 'job': _text(row['job'])}
    return triggers


def _context_reading(record, owner):
    # A hold can span a handoff, but its token count belongs only to the predecessor.
    if not record or record.get('instance') != owner:
        return {}
    return {key: telemetry.number(record.get(key)) for key in ('used', 'limit', 'threshold')}


def _context_usage(service, reading, backend, native, metrics):
    from .service import _context_guard_threshold
    latest = metrics.get('tokens', {}).get('latest', {})
    observed = context_control.native_usage(native) or context_control.receipt_usage(latest)
    if not observed and reading.get('used') is None:
        return None
    limit = telemetry.number(backend.get('context')) or reading.get('limit') or context_control.DEFAULT_WINDOW
    threshold = reading.get('threshold') or _context_guard_threshold(service)
    if service.get('config', {}).get('context_guard_enabled', True) is False:
        threshold = None
    return dict(used=max(reading.get('used') or 0, observed), limit=limit, threshold=threshold)


def _read_snapshot_db(root):
    with contextlib.closing(dbs.reader(root)) as db:
        identities = [item for item in dbs.objects(db, 'identities') if item.get('state') != 'deleted']
        stations = {station['id']: station for station in dbs.objects(db, 'stations')}
        holds = {row['id']: json.loads(row['body']) for row in db.execute(
            "SELECT id,body FROM objects WHERE kind='context_controls'")}
        for identity in identities:
            record = holds.get(identity['id'])
            identity['_refreshing'] = context_control.holds(record, identity['instance'])
            identity['_context'] = _context_reading(record, identity['instance'])
        jobs = []
        for row in db.execute(
            "SELECT id, json_remove(body, '$.history', '$.input') AS body "
            "FROM objects WHERE kind='ephemera' AND json_extract(body, '$.state') IS NOT 'deleted'"
        ):
            item = json.loads(row['body'])
            res = item.get('result') if isinstance(item.get('result'), dict) else None
            st = res.get('status') if isinstance(res, dict) and isinstance(res.get('status'), dict) else None
            inst = st.get('instance') if isinstance(st, dict) and isinstance(st.get('instance'), dict) else None
            counts = res.get('input_counts') if isinstance(res, dict) and isinstance(res.get('input_counts'), dict) else None
            record = holds.get(context_control.key({}, row['id']))
            jobs.append({
                'id': row['id'], 'origin': item.get('origin'), 'name': item.get('name'), 'title': item.get('title'),
                'parent': item.get('parent'), 'station': item.get('station'),
                'created_at': item.get('created_at'), 'state': item.get('state'), 'backend': item.get('backend'),
                '_refreshing': context_control.holds(record, row['id']),
                '_context': _context_reading(record, row['id']),
                'successor': item.get('successor'), 'parent_job': item.get('parent_job'),
                '_driver': item.get('driver'),
                '_pid': item.get('pid'),
                '_cached_phase': st.get('phase') if isinstance(st, dict) else None,
                '_cached_revision': st.get('revision') if isinstance(st, dict) else None,
                '_cached_exhausted': inst.get('exhausted') if isinstance(inst, dict) else None,
                '_cached_counts': counts,
            })
        controls = dbs.objects(db, 'control_intents')
        sources = dbs.objects(db, 'sources')
        source_status = dbs.objects(db, 'source_status')
        timer_ids = [s['id'] for s in sources if s.get('kind') == 'timer'
                     or any(k in s for k in ('cron', 'daily', 'every_seconds', 'at'))]
        cursors = {}
        for start in range(0, len(timer_ids), 400):
            batch = timer_ids[start:start + 400]
            marks = ','.join('?' for _ in batch)
            cursors.update((key, json.loads(body)) for key, body in db.execute(
                f"SELECT id,body FROM objects WHERE kind='cursors' AND id IN ({marks})", batch))
        # Only the subject id is read from payloads, to time each agent's and job's latest activity.
        tail = [dict(row) for row in db.execute(
            "SELECT id, type, at, publisher, CASE WHEN json_valid(payload) THEN "
            "COALESCE(json_extract(payload, '$.job'), json_extract(payload, '$.identity')) END AS subject, "
            "CASE WHEN json_valid(payload) THEN json_extract(payload, '$.execution') END AS execution "
            "FROM events ORDER BY seq DESC LIMIT ?", (_EVENT_TAIL,))]
        delivery_rows = [dict(row) for row in db.execute('SELECT target, status, COUNT(*) AS n FROM deliveries GROUP BY target, status')]
        scheduled_jobs = dbs.objects(db, 'scheduled_jobs')
    return identities, stations, jobs, controls, sources, source_status, cursors, tail, delivery_rows, scheduled_jobs


async def _build_snapshot(service, runtime):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    # Runtime-only changes do not invalidate the upper-layer projection.
    revision = dbs.file_revision(Path(service['root']) / 'events.sqlite3')
    cached = service.get('_dashboard_projection')
    if cached and revision is not None and cached[0] == revision:
        projection = cached[1]
    else:
        projection = await asyncio.to_thread(_read_snapshot_db, service['root'])
        service['_dashboard_projection'] = (revision, projection)
    identities, stations, jobs, controls, sources, source_status, cursors, tail, delivery_rows, scheduled_jobs = projection

    recent, last_probe, last_active, alerts = _event_views(tail, time.time())
    backends = await _runtime_get(service, runtime, 'backends') or {}
    metrics = _metrics(await _runtime_get(service, runtime, 'metrics'))
    subjects = [(identity, identity['instance']) for identity in identities] + [(job, job['id']) for job in jobs]
    live = [ident for subject, ident in subjects if subject.get('_driver') != 'external'
            and not (subject.get('_cached_phase') is not None and subject.get('state') in _TERMINAL_JOB_PHASES)]
    summaries = None
    if live:
        try:
            response = await asyncio.wait_for(runtime(service, 'execution-summaries', {'ids': live}), 1.2)
            if isinstance(response, dict):
                summaries = response
        except (KeyError, TypeError, ValueError):
            # Legacy schedulers expose only individual status reads.
            pass
        except Exception:
            summaries = {}
    sem = asyncio.Semaphore(4)
    observations = await asyncio.gather(*(_execution_view(service, runtime, subject, ident, backends, sem=sem, summaries=summaries)
                                        for subject, ident in subjects))
    machine = await telemetry.snapshot(service)
    live_instances = machine.get('instances') if isinstance(machine.get('instances'), dict) else {}
    machine = {**machine, 'instances': {
        ident: _merge_instance_telemetry(observed['input_counts'], live_instances.get(ident))
        for (_, ident), observed in zip(subjects, observations)
    }}
    executions = {ident: observed for (_, ident), observed in zip(subjects, observations)}
    for subject, ident in subjects:
        executions[ident]['context'] = _context_usage(
            service, subject['_context'], backends.get(subject.get('backend'), {}),
            live_instances.get(ident, {}), metrics['instances'].get(ident, {}))
    triggers = _turn_triggers(service, {request: ident for ident, observed in executions.items()
                                        for request in observed.pop('_running', [])})
    for ident, observed in executions.items():
        observed['trigger'] = triggers.get(ident)
    deliveries, pending_by_target = Counter(), Counter()
    for row in delivery_rows:
        deliveries[row['status']] += row['n']
        if row['status'] == 'pending':
            pending_by_target[row['target']] += row['n']
    pending_controls = [control for control in controls if control.get('state', 'pending') not in _TERMINAL_CONTROLS]
    pending_by_identity = Counter(control.get('identity') for control in pending_controls)
    # Count current running jobs once per stable origin, even across replacements.
    # The identity supervises its entire tree; a job displays its immediate children.
    origins = {job['id']: job['origin'] or job['id'] for job in jobs}
    active = {}
    for job in jobs:
        if (job['successor'] or job['state'] in _TERMINAL_JOB_PHASES or
                executions[job['id']]['actual_phase'] != 'running'):
            continue
        active.setdefault(job['parent'], set()).add(origins[job['id']])
        if job['parent_job']:
            owner = origins.get(job['parent_job'], job['parent_job'])
            active.setdefault(owner, set()).add(origins[job['id']])
    children, children_by_parent = [], {}
    for job in jobs:
        child = {'id': job['id'], 'origin': job['origin'], 'name': job.get('name'), 'title': job.get('title'),
                 'parent': job.get('parent'), 'station': job.get('station'),
                 'address': None if job['successor'] else origins[job['id']],
                 'active_children': len(active.get(origins[job['id']], ())),
                 'refreshing_context': job['_refreshing'],
                 'created_at': job.get('created_at'),
                 'last_active': _latest_activity(last_active, job['id']), **executions[job['id']]}
        children.append(child)
        children_by_parent.setdefault(child['parent'], []).append(child)
    views = []
    for identity in identities:
        ident = identity['id']
        own_children = children_by_parent.get(ident, [])
        views.append({
            'id': ident, 'name': identity.get('definition', {}).get('name', ident),
            'instance': identity['instance'], **executions[identity['instance']],
            'address': ident, 'active_children': len(active.get(ident, ())),
            'refreshing_context': identity['_refreshing'],
            'last_active': _latest_activity(last_active, ident, identity['instance']),
            'compaction': identity.get('compaction', True), 'station': identity['station'],
            'station_grants': _station_grants(stations.get(identity['station']), identity['station']),
            'children': own_children,
            'counts': {'pending_deliveries': pending_by_target[ident],
                       'pending_controls': pending_by_identity[ident], 'children': len(own_children)},
        })
    schedules = _schedule_views(sources, cursors, hub_labels.labels(service['root'], 'schedules'))
    names = hub_labels.labels(service['root'], 'agents')
    live_instances = (machine.get('instances') or {}) if isinstance(machine, dict) else {}
    for agent in views + children:
        if agent['id'] in names:
            agent['purpose'] = names[agent['id']]
        inst_live = live_instances.get(agent.get('instance') or agent['id']) or {}
        if agent.get('locality') == 'local':
            if (inst_live.get('reading') or 0) > 0:
                agent['engine_phase'] = 'prefill'
            elif (inst_live.get('decoding') or 0) > 0:
                agent['engine_phase'] = 'decode'
            if inst_live.get('benched'):
                agent['benched'] = True
    backends_list = sorted(backends.keys()) if isinstance(backends, dict) else []
    return {
        'generated_at': time.time(), 'identities': views, 'telemetry':machine,
        'backends': backends_list,
        'local_models': {name: info['model'] for name, info in backends.items()
                         if info.get('location') == 'local' and isinstance(info.get('model'), str)},
        'scheduled_jobs': scheduled_jobs,
        'children': {'total': len(children), 'by_phase': dict(Counter(child['actual_phase'] for child in children)), 'items': children},
        'metrics': metrics, 'lifecycle': {'latest': recent[0] if recent else None, 'recent': recent},
        'health': {'last_probe_at': last_probe, 'alert_window_seconds': _ALERT_WINDOW_SECONDS, 'alerts': alerts},
        'schedules': schedules,
        'counts': {
            'identities': len(views), 'children': len(children),
            'pending_deliveries': deliveries['pending'], 'deliveries_by_status': dict(deliveries),
            'pending_controls': len(pending_controls), 'controls_by_state': dict(Counter(control.get('state', 'pending') for control in controls)),
            'sources': {'total': len(sources), 'enabled': sum(source.get('enabled', True) for source in sources),
                        'healthy': sum(status.get('ok') is True for status in source_status),
                        'unhealthy': sum(status.get('ok') is False for status in source_status)},
            'schedules': len(schedules),
        },
    }


def _throughput_view(raw):
    """Whitelist the scheduler's continuous wall-time 1-pole EMA decode and prefill rates."""
    import math
    raw = raw if isinstance(raw, dict) else {}
    tau = telemetry.number(raw.get('tau_seconds'))
    now = telemetry.number(raw.get('now'))
    eff_tau = tau if (tau is not None and tau > 0) else 3.0

    def _rate(tok, at):
        if now is not None:
            return tok * math.exp(-max(0.0, now - at) / eff_tau) / eff_tau
        return tok / eff_tau

    items = raw.get('instances') if isinstance(raw.get('instances'), dict) else {}
    instances = {}
    decode_tps = 0.0
    for ident, item in items.items():
        if not (isinstance(ident, str) and ident and isinstance(item, dict)):
            continue
        tok = telemetry.number(item.get('tokens'))
        at = telemetry.number(item.get('at'))
        if tok is None or at is None:
            continue
        tps = _rate(tok, at)
        decode_tps += tps
        instances[ident] = {'tps': round(tps, 3), 'tokens_over_tau_window': tok, 'at': at}

    out = {
        'tau_seconds': tau,
        'now': now,
        'decoding': bool(raw.get('decoding')),
        'prefilling': bool(raw.get('prefilling')),
        'decode_tps': round(decode_tps, 3),
        'prefill_tps': 0.0,
        'instances': instances,
    }
    for key in ('decode_reading', 'prefill_reading'):
        reading = telemetry.number(raw.get(key))
        if reading is not None:
            out[key] = reading
    pf_items = raw.get('prefill') if isinstance(raw.get('prefill'), dict) else {}
    if pf_items:
        pf = {}
        prefill_tps = 0.0
        for ident, item in pf_items.items():
            if not (isinstance(ident, str) and ident and isinstance(item, dict)):
                continue
            tok = telemetry.number(item.get('tokens'))
            at = telemetry.number(item.get('at'))
            if tok is None or at is None:
                continue
            tps = _rate(tok, at)
            prefill_tps += tps
            entry = {'tps': round(tps, 3), 'tokens_over_tau_window': tok, 'at': at}
            pos = telemetry.number(item.get('position'))
            tot = telemetry.number(item.get('total'))
            if pos is not None and tot is not None and tot > 0:
                entry['position'] = pos
                entry['total'] = tot
            pf[ident] = entry
        if pf:
            out['prefill_tps'] = round(prefill_tps, 3)
            out['prefill'] = pf
    return out


def _chart_sample(raw):
    if not isinstance(raw, dict) or not all(
            isinstance(raw.get(key), bool) for key in ('decoding', 'prefilling')):
        return None
    now = telemetry.number(raw.get('now'))
    direct_dec = telemetry.number(raw.get('decode_tps'))
    direct_pf = telemetry.number(raw.get('prefill_tps'))
    if now is not None and direct_dec is not None and direct_pf is not None:
        return {'at': int(now), 'decode_tps': direct_dec, 'prefill_tps': direct_pf}
    view = _throughput_view(raw)
    if view['now'] is None or not view['tau_seconds']:
        return None
    sample = {'at': int(view['now'])}
    for key in ('decode_tps', 'prefill_tps'):
        rate = view.get(key)
        if telemetry.number(rate) is None:
            return None
        sample[key] = rate
    return sample


async def chart_frames(service):
    """Relay phase transitions and rate changes without per-instance metadata."""
    url = service['config']['scheduler_url'].rstrip('/') + '/telemetry/stream'
    headers = {'Authorization': 'Bearer ' + service['runtime_token']}
    try:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=3, sock_read=25)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers=headers, allow_redirects=False) as upstream:
                if upstream.status != 200:
                    return
                named_event = False
                async for line in upstream.content:
                    if service.get('closing'):
                        return
                    if line.startswith(b':'):
                        yield b': keepalive\n\n'
                    elif not line.strip():
                        named_event = False
                    elif line.startswith(b'event:'):
                        named_event = True
                    elif not named_event and line.startswith(b'data:'):
                        sample = _chart_sample(json.loads(line[5:]))
                        if sample is None:
                            return
                        yield b'data: ' + json.dumps(sample).encode() + b'\n\n'
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OverflowError):
        pass


async def _chart_samples(service):
    """One-shot overview clients only need the initial reading."""
    try:
        async with asyncio.timeout(1), contextlib.aclosing(chart_frames(service)) as frames:
            async for frame in frames:
                if frame.startswith(b'data: '):
                    return [json.loads(frame[6:])]
    except TimeoutError:
        pass
    return []


async def chat_metrics(service, *, with_rates=True):
    """Expose aggregate chart inputs and numeric gauges only, never scheduler metadata."""
    if with_rates:
        samples, snapshot = await asyncio.gather(_chart_samples(service), telemetry.snapshot(service))
    else:
        samples, snapshot = [], await telemetry.snapshot(service)
    host, memory = snapshot['host'], snapshot['memory']
    gauges = {key: telemetry.number(host.get(key)) for key in (
        'gpu_busy_percent', 'gpu_temp_c', 'gpu_power_w', 'gpu_clock_mhz',
        'ram_used_bytes', 'ram_resident_bytes', 'ram_total_bytes')}
    if (gauges['gpu_busy_percent'] or 0) > 100:
        gauges['gpu_busy_percent'] = None
    headroom = memory.get('headroom_bytes') if memory.get('available') else None
    gauges['admission_headroom_bytes'] = int(headroom) if headroom is not None else None
    return {'window_seconds': 120, 'bucket_seconds': 1, 'samples': samples, 'gauges': gauges}


async def metrics(service, runtime):
    """Lightweight numeric-only throughput and host telemetry for localhost tools and agents."""
    try:
        tel = await runtime(service, 'telemetry')
    except Exception:
        tel = {}
    if not isinstance(tel, dict):
        tel = {}
    tp = tel.get('throughput') if isinstance(tel.get('throughput'), dict) else {}
    return {
        'now': tel.get('sampled_at') or time.time(),
        'tau_seconds': tp.get('tau_seconds', 3.0),
        'decode_tps': tp.get('decode_tps', tp.get('total_tps', 0.0)),
        'prefill_tps': tp.get('prefill_tps', tp.get('prefill_total_tps', 0.0)),
        'decode_instances': tp.get('instances') or {},
        'prefill_instances': tp.get('prefill') or {},
        'generation': tel.get('generation') or {},
        'memory': tel.get('memory') or {},
        'host': telemetry.host(),
    }


async def stream(service, request):
    """Push throughput, activity changes and upper-state changes as server-sent events.

    Nothing is polled. The scheduler pushes token rates and content-free
    activity wakes; CointOS commits wake upper-layer state changes. If the
    scheduler's stream is down, the browser connection stays open, gets an
    `offline` event, and the relay retries upstream with capped exponential
    backoff while upper-state events continue to flow.
    """
    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store'})
    await response.prepare(request)
    await response.write(b'retry: 2000\n\n')
    url = service['config']['scheduler_url'].rstrip('/') + '/telemetry/stream'
    headers = {'Authorization': 'Bearer ' + service['runtime_token']}
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=45)
    delay = _STREAM_RETRY_MIN
    # A service stop must not wait for the next upstream frame or retry sleep.
    current = asyncio.current_task()
    if current is not None:
        service.setdefault('stream_tasks', set()).add(current)
    write_lock = asyncio.Lock()
    async def send_raw(chunk: bytes):
        async with write_lock:
            await response.write(chunk)

    host_interval = float((service.get('config') or {}).get('dashboard_host_interval', 1.0))
    async def push_host():
        while not service.get('closing'):
            await asyncio.sleep(host_interval)
            if service.get('closing'):
                return
            try:
                sample = telemetry.host()
            except Exception:
                continue
            if sample:
                await send_raw(('event: host\ndata: ' + json.dumps(sample) + '\n\n').encode())

    state_task = None
    state_watcher = None
    state_dirty = None
    if service.get('root') is not None:
        try:
            state_watcher = dbs.get_watcher(service)
            state_dirty = state_watcher.subscribe()
        except Exception:
            state_watcher = None
            state_dirty = None
    if state_dirty is not None:
        async def push_state():
            try:
                while not service.get('closing'):
                    await state_dirty.wait()
                    await asyncio.sleep(0.25)
                    state_dirty.clear()
                    if service.get('closing'):
                        return
                    await send_raw(b'event: state\ndata: {}\n\n')
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                state_watcher.unsubscribe(state_dirty)
        state_task = asyncio.create_task(push_state())

    host_task = asyncio.create_task(push_host()) if host_interval > 0 else None
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while not service.get('closing'):
                event_name = 'message'
                try:
                    async with session.get(url, headers=headers) as upstream:
                        if upstream.status == 200:
                            delay = _STREAM_RETRY_MIN
                            async for raw_line in upstream.content:
                                line = raw_line.rstrip(b'\r\n')
                                if not line:
                                    event_name = 'message'
                                elif line.startswith(b'event:'):
                                    event_name = line[6:].strip().decode('utf-8', 'replace')
                                elif line.startswith(b'data: '):
                                    if event_name == 'activity':
                                        await send_raw(b'event: activity\ndata: {}\n\n')
                                    else:
                                        view = _throughput_view(json.loads(line[6:]))
                                        await send_raw(('data: ' + json.dumps(view) + '\n\n').encode())
                                elif line.startswith(b':'):
                                    await send_raw(b': keepalive\n\n')
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    pass
                await send_raw(b'event: offline\ndata: {}\n\n')
                await asyncio.sleep(delay)
                delay = min(delay * 2, _STREAM_RETRY_MAX)
    except (ConnectionError, asyncio.CancelledError):
        pass  # the browser went away
    finally:
        if state_task is not None:
            state_task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await state_task
        if host_task is not None:
            host_task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await host_task
        if current is not None:
            service.setdefault('stream_tasks', set()).discard(current)
    return response


def page():
    """Return the self-contained CointOS-styled dashboard."""
    return _HTML


_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CointOS · Dashboard</title>
<style>
:root{
  color-scheme:light;
  --bg:#f4f4f1;
  --panel:#ffffff;
  --sunk:#f9f9f7;
  --ink:#17191e;
  --ink-2:#4b505a;
  --ink-3:#787d87;
  --line:#e7e6e1;
  --line-2:#d5d4cd;
  --live:#0b7a69;
  --live-bg:#e4f3ef;
  --live-line:#a9dccf;
  --warn:#965600;
  --warn-bg:#fcf2df;
  --warn-line:#efd09a;
  --fault:#b3202e;
  --fault-bg:#fbe9eb;
  --fault-line:#efb8be;
  --r:10px;
  --sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --mono:ui-monospace,"SFMono-Regular","JetBrains Mono",Menlo,Consolas,monospace;
  --prefill:#eab308; --prefill-text:#ca8a04; --prefill-bg:rgba(234,179,8,.12);
}
*{box-sizing:border-box;}
[hidden] { display: none !important; }
html{scrollbar-gutter:stable;}
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font:14px/18px var(--sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;}
body{white-space:nowrap;}
button,input,select,textarea{font:inherit;color:inherit;}
textarea{white-space:pre-wrap;}
/* Every line of text is one line: it never wraps, and is cut with an ellipsis (full text on hover). */
.t{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;}
.muted{color:var(--ink-3);}
.l1{height:18px;}
.l2{height:18px;font-size:12.5px;color:var(--ink-3);}
.scroll{overflow-y:auto;scrollbar-gutter:stable;}

/* Buttons: fixed heights */
.btn{appearance:none;display:inline-flex;align-items:center;justify-content:center;gap:6px;cursor:pointer;flex:none;
  height:30px;padding:0 11px;border-radius:7px;border:1px solid var(--line-2);background:var(--panel);color:inherit;text-decoration:none;
  font-size:13px;font-weight:560;line-height:1;transition:background .12s,border-color .12s;}
.btn:hover:not(:disabled){background:var(--sunk);border-color:var(--ink-3);}
.btn:disabled{opacity:.45;cursor:not-allowed;}
.btn:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2px solid var(--live);outline-offset:2px;}
.btn.primary{background:var(--ink);border-color:var(--ink);color:#fff;}
.btn.primary:hover:not(:disabled){background:#30343c;border-color:#30343c;}
.btn.quiet{background:transparent;border-color:transparent;color:var(--ink-2);}
.btn.quiet:hover:not(:disabled){background:rgba(0,0,0,.05);border-color:transparent;color:var(--ink);}
.btn.stop:hover:not(:disabled){color:var(--fault);background:var(--fault-bg);}
.btn.sm{height:26px;padding:0 9px;font-size:12.5px;border-radius:6px;}
.link{appearance:none;border:0;background:none;padding:0;cursor:pointer;color:var(--ink-2);text-align:left;max-width:100%;
  text-decoration:underline;text-decoration-color:var(--line-2);text-underline-offset:3px;font-size:inherit;line-height:18px;}
.link:hover{color:var(--ink);text-decoration-color:var(--ink-3);}

/* Header */
.top{position:sticky;top:0;z-index:20;height:50px;background:rgba(244,244,241,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);}
.top-in{max-width:1240px;height:49px;margin:0 auto;padding:0 24px;display:grid;
  grid-template-columns:auto minmax(0,1fr) 156px 416px;align-items:center;gap:14px;}
.brand{font-weight:760;letter-spacing:-.02em;font-size:15px;}
.summary{color:var(--ink-2);}
.conn{display:flex;align-items:center;gap:7px;width:100%;height:28px;padding:0 11px;border-radius:999px;cursor:pointer;
  border:1px solid var(--line-2);background:var(--panel);font-size:12.5px;font-weight:600;color:var(--ink-2);}
.conn.ok{color:var(--live);border-color:var(--live-line);background:var(--live-bg);}
.conn.warn{color:var(--warn);border-color:var(--warn-line);background:var(--warn-bg);}
.conn.err{color:var(--fault);border-color:var(--fault-line);background:var(--fault-bg);}
.conn .t{flex:1;text-align:left;}
.ctl{display:flex;align-items:center;justify-content:flex-end;gap:6px;width:416px;min-width:0;white-space:nowrap;}
#global-controls{width:100%;}
.ro{font-size:12.5px;color:var(--ink-3);}
.menu{position:relative;}
.menu summary{list-style:none;}
.menu summary::-webkit-details-marker{display:none;}
.menu-pop{position:absolute;right:0;top:calc(100% + 6px);z-index:30;width:210px;padding:5px;
  background:var(--panel);border:1px solid var(--line-2);border-radius:9px;box-shadow:0 10px 28px rgba(20,20,25,.12);
  display:flex;flex-direction:column;}
.menu-pop .btn{justify-content:flex-start;width:100%;}

/* Layout: every panel has a fixed height and scrolls inside */
main{max-width:1240px;margin:0 auto;padding:16px 24px 48px;display:flex;flex-direction:column;gap:20px;}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);min-width:0;overflow:hidden;}
.sec-head{height:30px;display:flex;align-items:center;justify-content:space-between;gap:12px;margin:0 2px 6px;}
h2{margin:0;font-size:15px;font-weight:680;letter-spacing:-.01em;}
h2 .count{font-weight:500;color:var(--ink-3);margin-left:6px;}
.eyebrow{font-size:12.5px;color:var(--ink-3);}

/* State marks */
.dot{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block;flex:none;}
.dot.hollow{background:transparent;box-shadow:inset 0 0 0 1.5px currentColor;}
.pulse{animation:pulse 1.6s ease-in-out infinite;}
@keyframes pulse{0%,100%{opacity:1;}50%{opacity:.3;}}
.state{display:flex;align-items:center;gap:7px;font-weight:600;font-size:13px;height:18px;}
.state .t{flex:1;}
.state.live{color:var(--live);}
.state.warn{color:var(--warn);}
.state.fault{color:var(--fault);}
.state.idle{color:var(--ink-2);}
.state.done{color:var(--ink-3);font-weight:500;}
.state.prefill{color:var(--prefill-text);}

/* Attention */

/* Local inference */
.engine{height:316px;display:grid;grid-template-columns:minmax(0,1fr) 340px;}
.eng-main{padding:16px 20px;min-width:0;display:grid;grid-template-rows:18px 42px 20px minmax(0,1fr);row-gap:3px;}
.eng-eyebrow{display:flex;align-items:center;justify-content:space-between;gap:12px;}
.stream-state{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--ink-3);width:150px;justify-content:flex-end;}
.stream-state.ok{color:var(--live);}
.stream-state.err{color:var(--warn);}
.big-row{display:flex;align-items:baseline;gap:28px;flex-wrap:nowrap;}
.big{display:flex;align-items:baseline;gap:8px;font-size:36px;line-height:42px;font-weight:720;letter-spacing:-.03em;color:var(--ink-3);}
.big.live{color:var(--live);}
.big.pf.live{color:var(--prefill-text);}
.big-num{display:inline-block;min-width:4.2ch;}
.big .unit{font-size:15px;font-weight:550;letter-spacing:0;color:var(--ink-3);}
.eng-sub{color:var(--ink-2);line-height:20px;}
.spark-box{display:flex;flex-direction:column;min-height:0;}
.spark-wrap{position:relative;flex:1;min-height:0;}
.spark{position:absolute;inset:0;width:100%;height:100%;display:block;overflow:visible;}
.spark-area{fill:var(--live-bg);}
.spark-line{fill:none;stroke:var(--live);stroke-width:1.8;stroke-linejoin:round;stroke-linecap:round;}
.spark-pf-area{fill:var(--prefill-bg);}
.spark-pf-line{fill:none;stroke:var(--prefill);stroke-width:1.8;stroke-linejoin:round;stroke-linecap:round;}
.spark-base{stroke:var(--line-2);stroke-width:1;}
.spark-cap{height:22px;display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:12px;color:var(--ink-3);}
.legend-dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:middle;}
.legend-dot.dec{background:var(--live);}
.legend-dot.pf{background:var(--prefill);}
.eng-side{border-left:1px solid var(--line);background:var(--sunk);padding:16px 20px;display:flex;flex-direction:column;gap:12px;min-width:0;}
.gauge-top{height:18px;display:flex;align-items:center;justify-content:space-between;gap:10px;}
.gauge-k{font-size:12.5px;color:var(--ink-3);flex:none;}
.gauge-top .link{font-size:12.5px;flex:none;}
.gauge-v{font-weight:650;text-align:right;}
.bar{height:6px;border-radius:3px;background:var(--line);margin-top:6px;overflow:hidden;}
.bar > i{display:block;height:100%;width:0;background:var(--ink-2);border-radius:3px;transition:width .45s linear;}
.bar.warn > i{background:var(--warn);}
.bar.fault > i{background:var(--fault);}
.gauge-sub{height:18px;font-size:12.5px;color:var(--ink-3);margin-top:4px;}
.side-rule{border-top:1px solid var(--line);flex:none;}
.kv{height:20px;display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:13px;}
.kv > span{color:var(--ink-3);flex:none;}
.kv > b{font-weight:600;text-align:right;flex:1;}
.kv > b.warn{color:var(--warn);}
.kv > b.fault{color:var(--fault);}
.kv > .link{flex:none;font-size:12.5px;}
.models{height:40px;}

/* Tables: fixed layout, fixed row heights, sticky headers */
.tbl{overflow:auto;scrollbar-gutter:stable;}
table.grid{width:100%;min-width:960px;table-layout:fixed;border-collapse:separate;border-spacing:0;}
.grid th{position:sticky;top:0;z-index:1;background:var(--panel);height:34px;padding:0 12px;font-size:12px;font-weight:560;
  color:var(--ink-3);text-align:left;border-bottom:1px solid var(--line);}
.grid td{height:48px;padding:0 12px;border-bottom:1px solid var(--line);vertical-align:middle;overflow:hidden;}
.grid .r{text-align:right;}
.grid tr.live td:first-child{box-shadow:inset 3px 0 var(--live);}
.grid tr.empty td{height:48px;color:var(--ink-3);}
.cell{min-width:0;}
.agent-name{appearance:none;border:0;background:none;padding:0;cursor:pointer;font-weight:660;font-size:14.5px;text-align:left;
  display:block;max-width:100%;line-height:18px;}
.agent-name:hover{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--line-2);}
.actions{display:flex;gap:5px;justify-content:flex-end;}
.btn.chat-link{width:30px;padding:0;}
.now .actions{display:grid;grid-template-columns:72px 30px;}
.now .chat-link{grid-column:2;grid-row:1;}
.now .transcript{grid-column:1/-1;}
.copy-id{font:500 11.5px/18px var(--mono);color:var(--ink-3);cursor:pointer;border-radius:4px;padding:0 3px;}
.copy-id:hover{background:var(--line);color:var(--ink);}
#agents-body{height:232px;}
.now{height:300px;display:flex;flex-direction:column;}
.now .tbl{flex:1;}
.who{font-weight:620;}


/* Lower row */
.lower{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr) minmax(0,.9fr);gap:16px;}
.lower .panel{height:340px;display:flex;flex-direction:column;}
.p-head{height:40px;flex:none;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:0 16px;border-bottom:1px solid var(--line);}
.p-head h2{flex:none;}
.p-head .eyebrow{text-align:right;}
.p-body{flex:1;padding:0 16px;}
.row{height:46px;display:flex;align-items:center;gap:12px;border-bottom:1px solid var(--line);font-size:13px;}
.row-main{flex:1;min-width:0;}
.row-end{flex:none;width:104px;text-align:right;}
.row-end.warn{color:var(--warn);font-weight:600;}
.ev{flex:1;min-width:0;display:flex;align-items:center;gap:9px;}
.ev .dot{color:var(--line-2);}
.ev.warn .dot{color:var(--warn);}
.ev.fault .dot{color:var(--fault);}
.ev.fault .l1{color:var(--fault);}
.times{color:var(--ink-3);font-size:12.5px;}
.trow{height:46px;display:flex;flex-direction:column;justify-content:center;border-bottom:1px solid var(--line);}
.trow .kv{height:18px;}
.trow .l2{text-align:right;}
.empty-line{height:46px;display:flex;align-items:center;color:var(--ink-3);}

/* Dialogs and toast */
dialog{border:1px solid var(--line-2);border-radius:12px;padding:0;width:min(520px,calc(100vw - 28px));
  background:var(--panel);color:var(--ink);box-shadow:0 24px 60px rgba(20,20,25,.22);}
dialog::backdrop{background:rgba(20,20,25,.38);}
.dlg-head{height:50px;padding:0 18px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:12px;}
.dlg-head h3{margin:0;font-size:15px;font-weight:680;}
.dlg-body{padding:16px 18px;display:flex;flex-direction:column;gap:12px;}
.det{gap:2px;}
.det .kv{height:24px;}
.field{display:flex;flex-direction:column;gap:5px;}
.field label{font-size:12.5px;color:var(--ink-2);font-weight:560;}
.field select,.field textarea,.field input{border:1px solid var(--line-2);border-radius:7px;padding:0 9px;background:var(--panel);font-size:13.5px;height:32px;}
.field textarea{height:120px;padding:7px 9px;resize:none;}
.field input{font-family:var(--mono);}
.sched-msg{height:18px;font-size:12.5px;}
.sched-msg.err{color:var(--fault);}
.sched-msg.ok{color:var(--live);}
.dlg-foot{height:52px;padding:0 18px;border-top:1px solid var(--line);background:var(--sunk);display:flex;align-items:center;justify-content:flex-end;gap:8px;border-radius:0 0 12px 12px;}
.toast{position:fixed;right:20px;bottom:20px;z-index:60;background:var(--ink);color:#fff;border-radius:8px;
  padding:0 14px;height:36px;display:flex;align-items:center;font-size:13px;font-weight:550;max-width:420px;opacity:0;transform:translateY(6px);
  pointer-events:none;transition:opacity .16s,transform .16s;box-shadow:0 8px 24px rgba(20,20,25,.18);}
.toast.show{opacity:1;transform:none;}
.toast.err{background:var(--fault);}

@media (max-width:1020px){
  .top-in{grid-template-columns:auto minmax(0,1fr) 150px auto;}
  .ctl{width:auto;}
  .engine{grid-template-columns:1fr;height:auto;}
  .eng-main{height:316px;}
  .eng-side{border-left:0;border-top:1px solid var(--line);}
  .lower{grid-template-columns:1fr;}
}
@media (max-width:680px){
  .top-in,main{padding-left:14px;padding-right:14px;}
  .top-in{grid-template-columns:auto minmax(0,1fr) auto;}
  .summary{display:none;}
}
</style>
</head>
<body>
<header class="top">
  <div class="top-in">
    <span class="brand">CointOS</span>
    <div id="summary" class="summary t"></div>
    <button id="live-btn" type="button" class="conn warn" title="Pause or resume updates; retries when offline">
      <span id="conn-dot" class="dot pulse"></span><span id="conn-text" class="t">Connecting…</span>
    </button>
    <div class="ctl">
      <span id="ro-pill" class="ro" hidden>Read-only</span>
      <span id="global-controls" class="ctl" hidden>
        <a class="btn sm" href="/dashboard/chat">Chat</a>
        <button id="btn-auth" type="button" class="btn sm">Authenticate</button>
        <button id="btn-msg-open" type="button" class="btn sm">Message</button>
        <button id="btn-spawn-open" type="button" class="btn sm">Start agent</button>
        <details id="more-menu" class="menu">
          <summary class="btn sm quiet" aria-label="More actions">More ▾</summary>
          <div class="menu-pop">
            <button id="btn-pause-all" type="button" class="btn quiet">Pause all agents</button>
            <button id="btn-resume-all" type="button" class="btn quiet">Resume all agents</button>
            <button id="btn-discover" type="button" class="btn quiet">Rediscover models</button>
          </div>
        </details>
      </span>
    </div>
  </div>
</header>

<main>
  <section class="panel engine" aria-labelledby="engine-title">
    <div class="eng-main">
      <div class="eng-eyebrow">
        <span id="engine-title" class="eyebrow t">Local inference</span>
        <span id="stream-state" class="stream-state err" title="Decode throughput is pushed by the scheduler as tokens are generated">
          <span class="dot"></span><span id="stream-text" class="t">connecting</span>
        </span>
      </div>
      <div class="big-row">
        <div id="tps" class="big" title="Live decode throughput: generated tokens per wall-clock second, smoothed over time. It falls towards zero when nothing decodes, and agents sharing the GPU in time slices split it rather than each adding their own speed.">
          <span id="tps-num" class="big-num">—</span><span id="tps-unit" class="unit">tok/s decode</span>
        </div>
        <div id="pf-tps" class="big pf" title="Live prefill throughput: prompt tokens processed per wall-clock second, smoothed with the same exponential follower and its own active scale.">
          <span id="pf-num" class="big-num">—</span><span class="unit">tok/s prefill</span>
        </div>
      </div>
      <div id="eng-sub" class="eng-sub"></div>
      <div class="spark-box">
        <div class="spark-wrap">
          <svg class="spark" viewBox="0 0 600 76" preserveAspectRatio="none" aria-hidden="true">
            <line class="spark-base" x1="0" y1="75.5" x2="600" y2="75.5" vector-effect="non-scaling-stroke"></line>
            <path id="spark-area" class="spark-area" d=""></path>
            <path id="spark-pf-area" class="spark-pf-area" d=""></path>
            <path id="spark-line" class="spark-line" d="" vector-effect="non-scaling-stroke"></path>
            <path id="spark-pf-line" class="spark-pf-line" d="" vector-effect="non-scaling-stroke"></path>
          </svg>
        </div>
        <div class="spark-cap"><span id="spark-cap" class="t">Throughput, last 2 min</span><span>now</span></div>
      </div>
    </div>
    <div class="eng-side">
      <div>
        <div class="gauge-top"><span class="gauge-k">GPU</span><span id="gpu-v" class="gauge-v t">unavailable</span></div>
        <div id="gpu-bar" class="bar"><i></i></div>
        <div id="gpu-sub" class="gauge-sub t"></div>
      </div>
      <div>
        <div class="gauge-top"><span class="gauge-k">Memory in use</span><span id="mem-v" class="gauge-v t">unavailable</span></div>
        <div id="mem-bar" class="bar"><i></i></div>
        <div id="mem-sub" class="gauge-sub t"></div>
      </div>
      <div class="kv" title="Runtime admission headroom for new GPU work. Not the same as free OS memory."><span>GPU admission headroom</span><b id="headroom-v" class="t">unavailable</b></div>
      <div class="side-rule"></div>
      <div id="models" class="models scroll"></div>
      <div>
        <div class="gauge-top"><span class="gauge-k">Scheduler</span><button id="sched-edit" type="button" class="link" style="visibility:hidden">Adjust</button></div>
        <div id="sched-v" class="gauge-sub t">unavailable</div>
      </div>
    </div>
  </section>

  <section aria-labelledby="now-title">
    <div class="sec-head"><h2 id="now-title" class="t">Working now</h2></div>
    <div class="panel now"><div id="now" class="tbl"></div></div>
  </section>

  <section aria-labelledby="agents-title">
    <div class="sec-head"><h2 id="agents-title" class="t">Agents<span id="agents-count" class="count"></span></h2></div>
    <div class="panel tbl" id="agents-body"></div>
  </section>


  <div class="lower">
    <section class="panel" aria-labelledby="upcoming-title">
      <div class="p-head"><h2 id="upcoming-title">Upcoming</h2></div>
      <div id="upcoming" class="p-body scroll"></div>
    </section>
    <section class="panel" aria-labelledby="activity-title">
      <div class="p-head"><h2 id="activity-title">Activity</h2><span class="eyebrow t">health probes hidden</span></div>
      <div id="activity" class="p-body scroll"></div>
    </section>
    <section class="panel" aria-labelledby="totals-title">
      <div class="p-head"><h2 id="totals-title">Runtime totals</h2></div>
      <div id="totals" class="p-body scroll"></div>
    </section>
  </div>
</main>

<dialog id="dlg-auth">
  <div class="dlg-head"><h3>Approve root commands</h3><button type="button" class="btn sm quiet" data-close="dlg-auth">Close</button></div>
  <div class="dlg-body" id="auth-requests"></div>
</dialog>

<dialog id="dlg-agent">
  <div class="dlg-head"><h3 id="agent-title" class="t">Agent</h3><button type="button" class="btn sm quiet" data-close="dlg-agent">Close</button></div>
  <div id="agent-body" class="dlg-body det"></div>
</dialog>

<dialog id="dlg-sched">
  <form id="form-sched">
    <div class="dlg-head"><h3>Scheduler settings</h3><button type="button" class="btn sm quiet" data-close="dlg-sched">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="in-chunk">Decode chunk (tokens per step)</label><input id="in-chunk" type="number" min="1" step="1" required></div>
      <div class="field"><label for="in-read">Prefill batch (tokens per step)</label><input id="in-read" type="number" min="1" step="1" required></div>
      <div class="field"><label for="in-slice">Time slice (seconds)</label><input id="in-slice" type="number" min="0.01" step="any" required></div>
      <div id="sched-msg" class="sched-msg t"></div>
    </div>
    <div class="dlg-foot">
      <button type="button" class="btn" data-close="dlg-sched">Cancel</button>
      <button id="sched-submit" type="submit" class="btn primary">Apply</button>
    </div>
  </form>
</dialog>

<dialog id="dlg-message">
  <form id="form-message">
    <div class="dlg-head"><h3>Message an agent</h3><button type="button" class="btn sm quiet" data-close="dlg-message">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="msg-to">Agent</label><select id="msg-to" required></select></div>
      <div class="field"><label for="msg-text">Message</label><textarea id="msg-text" placeholder="Delivered like any other inbound message" required></textarea></div>
    </div>
    <div class="dlg-foot">
      <button type="button" class="btn" data-close="dlg-message">Cancel</button>
      <button type="submit" class="btn primary">Send</button>
    </div>
  </form>
</dialog>

<dialog id="dlg-spawn">
  <form id="form-spawn">
    <div class="dlg-head"><h3>Start an agent</h3><button type="button" class="btn sm quiet" data-close="dlg-spawn">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="spawn-id">Parent agent</label><select id="spawn-id" required></select></div>
      <div class="field"><label for="spawn-backend">Model</label><select id="spawn-backend"></select></div>
      <div class="field"><label for="spawn-text">Task</label><textarea id="spawn-text" placeholder="What should this agent do?" required></textarea></div>
    </div>
    <div class="dlg-foot">
      <button type="button" class="btn" data-close="dlg-spawn">Cancel</button>
      <button type="submit" class="btn primary">Start agent</button>
    </div>
  </form>
</dialog>

<div id="toast" class="toast" role="status" aria-live="polite"></div>

<script>
(() => {
  let canControl = false;
  let pollPaused = false;
  let inFlight = false;
  let refreshQueued = false;
  let refreshTimer = null;
  let lastData = null;
  let toastTimer = null;
  let detailsId = null;
  let schedBusy = false;
  const inflightIds = new Set();
  const sigs = new WeakMap();
  const WINDOW_SECONDS = 120;
  const ALERT_MARKERS = ['fail', 'died', 'exhausted', 'unresponsive', 'wedge', 'stall', 'stuck', 'broken',
    'storm', 'pressure', 'memory.high', 'refusal', 'expired', 'hanging', 'push_lag', 'error'];
  const FAULT_MARKERS = ['fail', 'died', 'wedge', 'broken', 'exhausted', 'error'];
  const ROUTINE_TYPES = ['context.refreshed', 'execution.request.requeued', 'ephemeral.requeued'];
  const TERMINAL = ['complete', 'stopped', 'deleted', 'failed', 'cancelled'];
  const LIVE_HELP = 'Live share of decode throughput: this agent’s generated tokens per wall-clock second, smoothed over time.';

  const $ = (id) => document.getElementById(id);
  const liveBtn = $('live-btn');
  const connDot = $('conn-dot');
  const connText = $('conn-text');
  const toastEl = $('toast');

  /* ---------- helpers ---------- */
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function t(tag, cls, text, tip) {
    const n = el(tag, 't' + (cls ? ' ' + cls : ''), text);
    if (tip) n.dataset.tip = tip;
    return n;
  }
  function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }
  function fmtInt(v) { return isNum(v) ? Math.round(v).toLocaleString() : 'unavailable'; }
  function fmtCompact(v) {
    if (!isNum(v)) return 'unavailable';
    const a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return (v / 1e6).toFixed(a >= 1e8 ? 0 : 1) + 'M';
    if (a >= 1e4) return (v / 1e3).toFixed(1) + 'k';
    return Math.round(v).toLocaleString();
  }
  function fmtRate(v) { return isNum(v) ? v.toFixed(v >= 100 ? 0 : 1) + ' tok/s' : 'unavailable'; }
  function fmtPct(v, d) { return isNum(v) ? v.toFixed(d === undefined ? 0 : d) + '%' : 'unavailable'; }
  function fmtBytes(b) {
    if (!isNum(b)) return 'unavailable';
    const sign = b < 0 ? '−' : '';
    let v = Math.abs(b), i = 0;
    const u = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return sign + (i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + u[i];
  }
  function fmtDur(sec) {
    if (!isNum(sec)) return 'unknown';
    const s = Math.max(0, Math.floor(sec));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm';
    if (s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
    return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
  }
  function nowOf(data) { return data && isNum(data.generated_at) ? data.generated_at : Date.now() / 1000; }
  function fmtStamp(ts) { return isNum(ts) ? new Date(ts * 1000).toLocaleString() : 'unavailable'; }
  function fmtClock(ts) { return isNum(ts) ? new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''; }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }
  function showToast(msg, isErr) {
    toastEl.textContent = msg;
    toastEl.className = 'toast show' + (isErr ? ' err' : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.className = 'toast'; }, 3400);
  }
  /* A relative time whose text is refreshed in place, so re-renders that only move the clock change nothing else. */
  function ago(ts, cls, pre, post, tag) {
    if (!isNum(ts)) return t(tag || 'div', cls, (pre || '') + 'unknown');
    const n = t(tag || 'div', cls, '', fmtStamp(ts));
    n.dataset.at = String(ts);
    n.dataset.pre = pre || '';
    n.dataset.post = post === undefined ? ' ago' : post;
    return n;
  }
  function updateTimes(now) {
    for (const n of document.querySelectorAll('[data-at]')) {
      n.textContent = n.dataset.pre + fmtDur(now - Number(n.dataset.at)) + n.dataset.post;
    }
    for (const n of document.querySelectorAll('[data-due]')) {
      const d = Number(n.dataset.due) - now;
      n.textContent = d < -120 ? 'overdue ' + fmtDur(-d) : d <= 0 ? 'due now' : 'in ' + fmtDur(d);
      n.classList.toggle('warn', d < -120);
    }
  }
  /* Replace a container's children only when the rendered markup changed; keep its scroll position. */
  function swap(container, nodes) {
    const box = document.createElement('div');
    box.append(...nodes);
    const html = box.innerHTML;
    if (sigs.get(container) === html) return;
    const top = container.scrollTop, left = container.scrollLeft;
    container.replaceChildren(...box.childNodes);
    sigs.set(container, html);
    container.scrollTop = top;
    container.scrollLeft = left;
  }
  function copyId(id) {
    const s = el('button', 'btn sm', 'Copy reference');
    s.type = 'button';
    s.dataset.copy = id;
    return s;
  }
  function btn(label, cls, onClick, tip) {
    const b = el('button', 'btn ' + (cls || ''), label);
    b.type = 'button';
    if (tip) b.title = tip;
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }
  function cell(a, b, tip) {
    const d = el('div', 'cell');
    d.append(a instanceof Node ? a : t('div', 'l1', a));
    d.append(b instanceof Node ? b : t('div', 'l2', b || ''));
    if (tip) d.title = tip;
    return d;
  }
  function grid(cols, rows) {
    const tbl = el('table', 'grid');
    const cg = el('colgroup');
    const tr = el('tr');
    for (const c of cols) {
      const col = el('col');
      if (c.w) col.style.width = c.w;
      cg.append(col);
      const th = t('th', c.r ? 'r' : '', c.h);
      if (c.tip) th.title = c.tip;
      tr.append(th);
    }
    const thead = el('thead');
    thead.append(tr);
    const tbody = el('tbody');
    tbody.append(...rows);
    tbl.append(cg, thead, tbody);
    return tbl;
  }
  function row(cols, cells, cls) {
    const tr = el('tr', cls || '');
    cells.forEach((c, i) => {
      const td = el('td', cols[i] && cols[i].r ? 'r' : '');
      td.append(c instanceof Node ? c : t('div', '', c));
      tr.append(td);
    });
    return tr;
  }
  function wideRow(cols, node, cls) {
    const tr = el('tr', cls);
    const td = el('td');
    td.colSpan = cols.length;
    td.append(node instanceof Node ? node : t('div', '', node));
    tr.append(td);
    return tr;
  }
  function markerTone(type) {
    if (!type) return '';
    if (ROUTINE_TYPES.includes(type)) return '';
    if (FAULT_MARKERS.some((m) => type.includes(m))) return 'fault';
    if (ALERT_MARKERS.some((m) => type.includes(m))) return 'warn';
    return '';
  }
  function humanType(type) {
    const s = String(type || 'unknown').replace(/^execution[.]/, '').replace(/^ephemeral[.]/, 'agent ').replace(/[._]+/g, ' ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function backendParts(b) {
    if (!b) return ['none', ''];
    const local = lastData?.local_models?.[b];
    if (local) return [local, ''];
    const i = b.indexOf('/');
    return i < 0 ? [b, ''] : [b.slice(i + 1), b.slice(0, i)];
  }
  function modelCell(backend, locality) {
    const [model, provider] = backendParts(backend);
    if (model === 'default' && provider) return cell(provider, 'default model');
    return cell(model, provider || (locality === 'local' ? 'this machine' : ''));
  }

  const SMOOTH = 1.2;
  function makeChannel(minScale) {
    return {lanes:{}, ema:0, reading:0, running:false, lastAt:0,
            history:[], cursor:null, lastNonzero:null, scale:minScale, minScale};
  }
  const live = {
    connected:false, known:false,
    decode:makeChannel(30), prefill:makeChannel(250), prefillProg:{},
  };
  let rateEls = [], pfRateEls = [], rafId = 0, stream = null;

  function displayNow() {
    return performance.now() / 1000;
  }
  function advanceChannel(ch, now) {
    const left = now - WINDOW_SECONDS;
    if (ch.cursor === null) {
      ch.cursor = now;
      ch.history.push([left, 0], [now, 0]);
    }
    if (now <= ch.cursor) return;
    const x = isNum(ch.reading) && ch.reading >= 0 ? ch.reading : 0;
    const value = ch.ema, start = ch.cursor;
    const sample = t => x + (value - x) * Math.exp(-(t - start) / 0.35);
    for (let t = Math.max(left, start + 1/30); t < now - 0.000001; t += 1/30)
      ch.history.push([t, sample(t)]);
    ch.ema = sample(now);
    ch.cursor = now;
    if (ch.ema >= 0.05) ch.lastNonzero = now;
    ch.history.push([now, ch.ema]);
    // Keep the segment crossing the left edge intact.
    while (ch.history.length > 1 && ch.history[1][0] <= left) ch.history.shift();
  }
  function drawChannelSpark(ch, lineEl, areaEl, now) {
    advanceChannel(ch, now);
    const w = 600, h = 76, left = now - WINDOW_SECONDS;
    let peak = 0;
    for (const [at,v] of ch.history) if (at >= left) peak = Math.max(peak,v);
    const dt = Math.max(0, now - (ch.drawn ?? now));
    ch.drawn = now;
    const target = Math.max(ch.minScale, peak * 1.15);
    ch.scale += (target - ch.scale) * (1 - Math.exp(-dt / 0.7));
    const y = v => h - 70 * v / Math.max(peak, ch.scale);
    const x = t => w * (t-left) / WINDOW_SECONDS;
    // Project the same immutable samples at the current scroll and scale.
    let d = '';
    for (const [at, v] of ch.history)
      d += (d ? ' L' : 'M') + x(at).toFixed(3) + ',' + y(v).toFixed(3);
    lineEl.setAttribute('d', d);
    areaEl.setAttribute('d', d + ' L600,76 L0,76 Z');
    return {total:ch.ema,peak};
  }
  function fmtPfProgress(id, fallback) {
    const p = live.prefillProg[id];
    if (p && isNum(p.position) && isNum(p.total) && p.total > 0) {
      const pct = Math.min(100, Math.round(p.position / p.total * 100));
      return fmtCompact(p.position) + ' / ' + fmtCompact(p.total) + ' (' + pct + '%)';
    }
    return fallback || '';
  }
  function drawLive() {
    const now = displayNow();
    const dec = drawChannelSpark(live.decode, $('spark-line'), $('spark-area'), now);
    const pf = drawChannelSpark(live.prefill, $('spark-pf-line'), $('spark-pf-area'), now);

    $('tps-num').textContent = live.known ? dec.total.toFixed(1) : '—';
    $('tps').className = 'big' + (dec.total >= 0.05 ? ' live' : '');

    $('pf-num').textContent = live.known ? (pf.total >= 100 ? String(Math.round(pf.total)) : pf.total.toFixed(1)) : '—';
    $('pf-tps').className = 'big pf' + (pf.total >= 0.05 ? ' live' : '');

    for (const n of rateEls) {
      const lane = live.decode.lanes[n.dataset.rate];
      const r = lane ? lane.ema : 0;
      n.textContent = r >= 0.05 ? fmtRate(r) : (n.dataset.idle || '');
    }
    for (const n of pfRateEls) {
      const id = n.dataset.pfRate;
      const lane = live.prefill.lanes[id];
      const r = lane ? lane.ema : 0;
      const prog = fmtPfProgress(id, n.dataset.pfFallback || '');
      const parts = [];
      if (prog) parts.push(prog);
      if (r >= 0.05) parts.push(fmtRate(r));
      n.textContent = parts.join(' · ') || (n.dataset.idle || '');
    }
    const cap = $('spark-cap');
    cap.textContent = '';
    const dDot = el('span', 'legend-dot dec');
    const pDot = el('span', 'legend-dot pf');
    cap.append(
      dDot,
      document.createTextNode('Decode ' + (dec.peak >= 0.05 ? 'peak ' + fmtRate(dec.peak) : 'idle') + '   '),
      pDot,
      document.createTextNode('Prefill ' + (pf.peak >= 0.05 ? 'peak ' + fmtRate(pf.peak) : 'idle')),
    );
  }
  function channelActive(ch, now) {
    return ch.running || ch.ema >= 0.05 || (ch.lastNonzero !== null && now - ch.lastNonzero <= WINDOW_SECONDS + 1);
  }
  function frame() {
    rafId = 0;
    drawLive();
    const now = displayNow();
    if (channelActive(live.decode, now) || channelActive(live.prefill, now)) kick();
  }
  function kick() {
    if (!rafId && !document.hidden) rafId = requestAnimationFrame(frame);
  }
  function setStreamState() {
    $('stream-state').className = 'stream-state ' + (live.connected ? 'ok' : 'err');
    $('stream-text').textContent = live.connected ? 'live from the scheduler' : 'scheduler stream offline';
  }
  function ingestChannel(ch, rawMap, reading, isRunning, fallbackTps) {
    const lanes = {};
    let at = 0, sum = 0;
    for (const [id, x] of Object.entries(rawMap || {})) {
      if (!x || !isNum(x.at) || !isNum(x.tps)) continue;
      lanes[id] = {at: x.at, ema: x.tps};
      at = Math.max(at, x.at);
      sum += x.tps;
    }
    ch.lanes = lanes;
    ch.running = Boolean(isRunning);
    ch.reading = isNum(fallbackTps) && fallbackTps >= 0 ? fallbackTps : sum;
    ch.lastAt = Math.max(at, ch.lastAt);
  }
  function ingest(d) {
    // Finish the previous input interval before switching rates or phases.
    const now = displayNow();
    advanceChannel(live.decode, now);
    advanceChannel(live.prefill, now);
    ingestChannel(live.decode, d.instances, d.decode_reading, d.decoding, d.decode_tps);
    ingestChannel(live.prefill, d.prefill, d.prefill_reading, d.prefilling, d.prefill_tps);
    const nextProg = {};
    for (const [id, x] of Object.entries(d.prefill || {})) {
      if (x && isNum(x.position) && isNum(x.total) && x.total > 0) {
        nextProg[id] = { position: x.position, total: x.total };
      }
    }
    live.prefillProg = nextProg;
  }
  function openStream() {
    if (stream) return;
    stream = new EventSource('/dashboard/stream');
    function offline() {
      live.connected = false; setStreamState();
      const now = displayNow();
      for (const ch of [live.decode,live.prefill]) {
        advanceChannel(ch, now);
        ch.running = false; ch.reading = 0;
      }
      kick();
    }
    stream.addEventListener('offline', offline);
    stream.addEventListener('activity', () => scheduleRefresh());
    stream.addEventListener('state', () => scheduleRefresh());
    stream.addEventListener('host', (ev) => {
      try { renderHostGauges(JSON.parse(ev.data)); } catch (err) {}
    });
    stream.onopen = () => scheduleRefresh(0);
    stream.onerror = offline;
    stream.onmessage = (ev) => {
      let d;
      try { d = JSON.parse(ev.data); } catch (err) { return; }
      if (!d || !isNum(d.tau_seconds) || d.tau_seconds <= 0 || !isNum(d.now)) return;
      ingest(d);
      live.known = true;
      if (!live.connected) { live.connected = true; setStreamState(); }
      kick();
    };
  }
  function rateEl(inst, cls, idle) {
    const n = t('div', cls, '', LIVE_HELP);
    n.dataset.rate = inst;
    n.dataset.idle = idle || '';
    return n;
  }
  function pfRateEl(inst, cls, fallback, idle) {
    const n = t('div', cls, '', 'Live prefill progress and smoothed rate pushed from the scheduler');
    n.dataset.pfRate = inst;
    n.dataset.pfFallback = fallback || '';
    n.dataset.idle = idle || '';
    return n;
  }

  /* ---------- derived state ---------- */
  function liveOf(data, inst) {
    const x = ((data.telemetry || {}).instances || {})[inst];
    return x && x.active ? x : null;
  }
  function livePhase(x) {
    if (!x) return null;
    if (isNum(x.reading) && x.reading > 0) return 'prefill';
    if (isNum(x.decoding) && x.decoding > 0) return 'decode';
    // Generated tokens are cumulative. running/queued count scheduler inputs, not inference.
    if (isNum(x.executing)) return x.executing > 0 ? 'active' : 'queued';
    return 'active';
  }
  function prefillSummary(x) {
    if (!x) return '';
    const total = isNum(x.prompt_tokens) && x.prompt_tokens > 0 ? x.prompt_tokens : null;
    const pos = isNum(x.prefill_position) ? x.prefill_position : (isNum(x.prefill_tokens) ? x.prefill_tokens : null);
    const pct = isNum(x.prefill_pct) ? x.prefill_pct : (total && pos !== null ? Math.min(100, pos / total * 100) : null);
    const parts = [];
    if (total && pos !== null) {
      parts.push(fmtCompact(pos) + ' / ' + fmtCompact(total) + (pct !== null ? ' (' + Math.round(pct) + '%)' : ''));
    } else if (total) {
      parts.push(fmtCompact(total) + ' token prompt');
    }
    if (isNum(x.prefill_tps) && x.prefill_tps > 0) parts.push(fmtRate(x.prefill_tps));
    return parts.join(' · ');
  }
  function stateOf(data, s, inst) {
    const x = liveOf(data, inst);
    const lp = livePhase(x);
    const p = s.actual_phase || 'unknown';
    if (p === 'paused') return { label: 'Paused', tone: 'warn', hollow: true };
    if (p === 'stopped') return { label: 'Stopped', tone: 'done', hollow: true };
    if (p === 'deleted') return { label: 'Deleted', tone: 'done', hollow: true };
    if (p === 'complete') return { label: 'Complete', tone: 'done', hollow: true };
    if (p === 'failed') return { label: 'Failed', tone: 'fault' };
    if (p === 'cancelled') return { label: 'Cancelled', tone: 'done', hollow: true };
    if (p === 'exhausted' || s.exhausted) return { label: 'Exhausted', tone: 'fault' };
    if (p === 'interrupted') return { label: 'Interrupted', tone: 'warn' };
    const a = s.activity && s.activity.busy ? s.activity : null;
    const running = (label) => ({ label, tone: 'live', pulse: true, group: 'running' });
    if (p === 'waiting')
      return { label: 'Waiting for events', tone: 'idle', group: 'waiting' };
    if (a && a.doing === 'tool') return running(toolWords(a.tool));
    if (a && a.doing === 'retrying') return { label: 'Retry scheduled', tone: 'warn', group: 'retrying' };
    if (lp === 'queued') {
      const pfDetail = prefillSummary(x);
      return { label: 'Inference queued', tone: 'live', ...(pfDetail ? { detail: pfDetail } : {}), group: 'queued' };
    }
    if (lp === 'prefill') return { label: 'Prefilling', tone: 'prefill', pulse: true, pfRate: inst, detail: prefillSummary(x), group: 'running' };
    const streaming = (label) => ({ ...running(label), rate: lp === 'decode' ? inst : null });
    if (a && a.doing === 'preparing') return streaming('Preparing tool call');
    if (a && a.doing === 'thinking') return streaming('Thinking');
    if (a && a.doing === 'writing') return streaming('Writing');
    if (lp === 'decode') return { label: 'Decoding', tone: 'live', pulse: true, rate: inst, group: 'running' };
    if (lp === 'active') return running('Inference in progress');
    if (a && a.doing === 'model') return { label: 'Waiting for the model', tone: 'live', group: 'waiting' };
    if (p === 'running' || a) return running('Working');
    if (p === 'queued') return { label: 'Input queued', tone: 'live', group: 'queued' };
    if (p === 'idle') return { label: 'Idle', tone: 'idle', hollow: true };
    if (p === 'active') return { label: 'Open', tone: 'idle' };
    if (p === 'creating') return { label: 'Starting', tone: 'idle' };
    return { label: p === 'unknown' ? 'Unknown' : p, tone: 'warn' };
  }
  function stateEl(st) {
    const s = el('div', 'state ' + st.tone);
    s.append(el('span', 'dot' + (st.pulse ? ' pulse' : '') + (st.hollow ? ' hollow' : '')), t('span', '', st.label));
    return s;
  }
  function stateCell(st, fallback) {
    if (st.rate) return cell(stateEl(st), rateEl(st.rate, 'l2', 'decoding'));
    if (st.pfRate) return cell(stateEl(st), pfRateEl(st.pfRate, 'l2', st.detail, 'prefilling'));
    return cell(stateEl(st), st.detail || fallback || '');
  }
  function isSession(c) { return c.actual_phase === 'active'; }
  function displayName(name) {
    return String(name || 'Agent').replace(/^event_[a-f0-9]+$/, 'Agent').replace(/^[a-z]/, c => c.toUpperCase());
  }
  function nameIndex(data) {
    const idx = {};
    for (const a of data.identities || []) idx[a.id] = displayName(a.name || a.id);
    for (const c of data.children?.items || []) idx[c.id] = displayName(c.name || c.title);
    return idx;
  }
  function parentLabel(c, names) {
    if (c.parent === '__interactive__') return 'interactive session';
    if (c.parent === '__standalone__') return 'standalone';
    return names[c.parent] || c.parent || 'none';
  }
  function jobTitle(c) { return displayName(c.title || c.name || 'Temporary agent'); }
  function subjects(data) {
    const map = {};
    for (const a of data.identities || []) map[a.instance] = { name: displayName(a.name || a.id), kind: 'agent', locality: a.locality, ref: a };
    for (const c of (data.children && data.children.items) || []) map[c.id] = { name: jobTitle(c), kind: 'job', locality: c.locality, ref: c };
    return map;
  }

  /* ---------- connection ---------- */
  function setConn(state, text) {
    liveBtn.className = 'conn ' + state;
    connDot.className = 'dot' + (state === 'ok' && !pollPaused ? ' pulse' : '');
    connText.textContent = text;
  }

  /* ---------- header summary ---------- */
  function renderSummary(data) {
    const parts = [];
    const ids = data.identities || [];
    const work = workingNow(data);
    const busy = work.filter((w) => w.kind === 'agent');
    if (busy.length) parts.push(busy.map((w) => displayName(w.ref.name || w.ref.id) + ' ' + w.state.label.toLowerCase()).join(', '));
    const unknown = (s) => stateOf(data, s, s.instance || s.id).label === 'Unknown';
    const missing = ids.filter(unknown).length;
    if (missing) parts.push(plural(missing, 'agent') + ' state unknown');
    else if (!busy.length && ids.length) {
      if (ids.every((a) => a.actual_phase === 'idle')) parts.push(ids.length === 1 ? 'Agent idle' : 'All ' + ids.length + ' agents idle');
      else parts.push('No agents working');
    }
    for (const kind of ['job', 'session']) {
      const groups = new Map();
      for (const w of work.filter((w) => w.kind === kind))
        groups.set(w.state.group, (groups.get(w.state.group) || 0) + 1);
      for (const group of ['running', 'queued', 'waiting', 'retrying'])
        if (groups.has(group)) parts.push(plural(groups.get(group), kind === 'job' ? 'temporary agent' : kind) + ' ' + group);
    }
    const missingJobs = ((data.children && data.children.items) || []).filter(unknown).length;
    if (missingJobs) parts.push(plural(missingJobs, 'temporary agent') + ' state unknown');
    $('summary').textContent = parts.join(' · ');
  }

  /* ---------- local inference ---------- */
  function renderHostGauges(host) {
    if (!host) return;
    const busy = isNum(host.gpu_busy_percent) ? host.gpu_busy_percent : null;
    $('gpu-v').textContent = busy === null ? 'unavailable' : fmtPct(busy) + ' busy';
    $('gpu-bar').firstElementChild.style.width = (busy || 0) + '%';
    $('gpu-bar').className = 'bar' + (isNum(host.gpu_temp_c) && host.gpu_temp_c >= 90 ? ' warn' : '');
    const g = [];
    if (isNum(host.gpu_temp_c)) g.push(host.gpu_temp_c.toFixed(0) + '°C');
    if (isNum(host.gpu_power_w)) g.push(host.gpu_power_w.toFixed(0) + ' W' + (host.power_sensor_label === 'PPT' ? ' package' : ''));
    if (isNum(host.gpu_clock_mhz)) g.push(Math.round(host.gpu_clock_mhz) + ' MHz');
    $('gpu-sub').textContent = g.join(' · ');

    const memOccupied = isNum(host.ram_resident_bytes) ? host.ram_resident_bytes : host.ram_used_bytes;
    if (isNum(memOccupied) && isNum(host.ram_total_bytes) && host.ram_total_bytes > 0) {
      const frac = memOccupied / host.ram_total_bytes;
      $('mem-v').textContent = fmtBytes(memOccupied) + ' of ' + fmtBytes(host.ram_total_bytes);
      $('mem-bar').firstElementChild.style.width = Math.min(100, frac * 100).toFixed(1) + '%';
      $('mem-bar').className = 'bar' + (frac > .95 ? ' fault' : frac > .85 ? ' warn' : '');
      const parts = [];
      if (isNum(host.ram_cached_bytes)) parts.push(fmtBytes(host.ram_cached_bytes) + ' file cache');
      if (isNum(host.ram_free_bytes)) parts.push(fmtBytes(host.ram_free_bytes) + ' free');
      else if (isNum(host.ram_available_bytes)) parts.push(fmtBytes(host.ram_available_bytes) + ' available');
      $('mem-sub').textContent = (parts.join(' · ') || '') + ' (/proc/meminfo)';
    } else {
      $('mem-v').textContent = 'unavailable';
      $('mem-bar').firstElementChild.style.width = '0%';
      $('mem-sub').textContent = '';
    }
  }
  function renderEngine(data) {
    const tel = data.telemetry || {};
    const host = tel.host || {};
    const mem = tel.memory || {};
    const sched = tel.scheduler || {};
    const subj = subjects(data);
    const lanes = Object.entries(tel.instances || {})
      .filter(([id, x]) => x && x.active && !(subj[id] && subj[id].locality === 'hosted'))
      .sort((a, b) => String(subj[a[0]] ? subj[a[0]].name : a[0]).localeCompare(String(subj[b[0]] ? subj[b[0]].name : b[0])));
    const phases = lanes.map(([, x]) => livePhase(x));

    const prefillLanes = lanes.filter(([, x]) => livePhase(x) === 'prefill');
    let sub;
    if (!sched.available) {
      sub = t('div', '', 'Scheduler runtime unavailable');
    } else if (lanes.length) {
      const queued = phases.filter((p) => p === 'queued').length;
      const prefilling = prefillLanes.length;
      sub = t('div', '', plural(lanes.length - queued, 'local request') + ' in progress' + (prefilling ? ' · ' + prefilling + ' prefilling' : '') + (queued ? ' · ' + queued + ' waiting' : ''));
    } else {
      let latest = null;
      for (const s of Object.values(subj)) {
        if (s.locality !== 'local' || !isNum(s.ref.last_active)) continue;
        if (!latest || s.ref.last_active > latest.ref.last_active) latest = s;
      }
      sub = latest ? ago(latest.ref.last_active, '', 'Idle · last local activity ', ' ago · ' + latest.name) : t('div', '', 'Idle · no local requests in progress');
    }
    swap($('eng-sub'), [sub]);
    renderHostGauges(host);
    const hr = $('headroom-v');
    hr.textContent = mem.available ? fmtBytes(mem.headroom_bytes) : 'unavailable';
    hr.className = 't' + (isNum(mem.headroom_bytes) && mem.headroom_bytes < 0 ? ' fault' : isNum(mem.headroom_bytes) && mem.headroom_bytes < 4 * 1024 ** 3 ? ' warn' : '');

    const models = (mem.models || []).map((m) => {
      const r = el('div', 'kv');
      r.append(el('span', '', 'Model'), t('b', '', (m.id || 'unknown') + (isNum(m.weights_bytes) ? ' · ' + fmtBytes(m.weights_bytes) : '') +
        (m.weights_reclaimable === true ? ' reclaimable' : m.weights_reclaimable === false ? ' pinned' : '')));
      return r;
    });
    swap($('models'), models.length ? models : [t('div', 'kv muted', 'No resident model reported')]);

    $('sched-v').textContent = sched.available && !sched.can_control ? 'Online · whole-turn' : sched.available
      ? 'decode chunk ' + fmtInt(sched.chunk_tokens) + ' · prefill batch ' + fmtInt(sched.read_chunk_tokens) + ' · slice ' + (isNum(sched.slice_seconds) ? sched.slice_seconds + ' s' : 'unavailable')
      : 'unavailable';
    $('sched-edit').style.visibility = canControl && sched.available && sched.can_control === true ? 'visible' : 'hidden';
  }

  /* ---------- agents ---------- */
  function renderAgents(data) {
    const ids = (data.identities || []).slice().sort((a, b) => String(a.name || a.id).localeCompare(String(b.name || b.id)));
    $('agents-count').textContent = ids.length ? String(ids.length) : '';
    const cols = [{ h: 'Agent' }, { h: 'State', w: '245px' }, { h: 'Model' }];
    if (canControl) cols.push({ h: '', w: '304px', r: true });
    const rows = [];
    if (!ids.length) rows.push(wideRow(cols, 'No persistent agents registered.', 'empty'));
    for (const a of ids) {
      const st = stateOf(data, a, a.instance);
      const nameBtn = t('button', 'agent-name', displayName(a.name || a.id), 'Show details');
      nameBtn.type = 'button';
      nameBtn.addEventListener('click', () => openDetails(a.id));

      const wanted = a.desired_phase;
      const trivial = wanted === a.actual_phase || (wanted === 'active' && ['idle', 'running', 'queued'].includes(a.actual_phase));
      const stCell = stateCell(st, !trivial && wanted && wanted !== 'unknown' ? 'requested: ' + wanted : '');

      const cells = [nameBtn, stCell, modelCell(a.backend, a.locality)];
      if (canControl) {
        const busy = inflightIds.has(a.id);
        const acts = el('div', 'actions');
        acts.append(btn('Console', 'sm', () => openViewer({ identity: a.id }), 'Open the native console in a terminal'));
        acts.append(chatLink(a, nameBtn.textContent));
        const paused = a.actual_phase === 'paused' || a.desired_phase === 'paused' || a.actual_phase === 'stopped';
        const toggle = paused
          ? btn(busy ? '…' : 'Resume', 'sm', () => sendAction(a.id, 'resume'))
          : btn(busy ? '…' : 'Pause', 'sm', () => sendAction(a.id, 'pause'));
        toggle.disabled = busy;
        toggle.style.width = '64px';
        acts.append(toggle);
        const stopB = btn(busy ? '…' : 'Stop', 'sm stop', () => {
          if (confirm('Stop ' + (a.name || a.id) + '? It will not wake for new events until resumed.')) sendAction(a.id, 'stop');
        });
        stopB.disabled = busy || a.actual_phase === 'stopped';
        stopB.style.width = '48px';
        acts.append(stopB);
        cells.push(acts);
      }
      rows.push(row(cols, cells, st.tone === 'live' ? 'live' : ''));
    }
    swap($('agents-body'), [grid(cols, rows)]);
  }

  function openDetails(id) {
    detailsId = id;
    fillDetails();
    $('dlg-agent').showModal();
  }
  function fillDetails() {
    const a = ((lastData && lastData.identities) || []).find((x) => x.id === detailsId);
    if (!a) { $('agent-title').textContent = 'Agent'; swap($('agent-body'), [t('div', 'kv muted', 'This agent is no longer registered.')]); return; }
    $('agent-title').textContent = displayName(a.name || a.id);
    const grants = a.station_grants || {};
    const ic = a.input_counts || {};
    const kv = (k, v) => {
      const d = el('div', 'kv');
      const b = t('b', '', v instanceof Node ? '' : v);
      if (v instanceof Node) b.append(v);
      d.append(el('span', '', k), b);
      return d;
    };
    swap($('agent-body'), [
      ...(a.purpose ? [kv('Role', a.purpose)] : []),
      kv('State', stateOf(lastData, a, a.instance).label + (a.desired_phase ? ' · requested ' + a.desired_phase : '')),
      kv('Model', backendParts(a.backend)[0]),
      kv('Runs on', a.locality || 'unknown'),
      kv('Workspace', displayName((a.station || 'Default').replace(/[-_]+/g, ' ')) + (grants.directory ? ' · ' + grants.directory : '')),
      kv('Tool connections', grants.mcp_servers && grants.mcp_servers.length ? grants.mcp_servers.join(', ') : 'none'),
      kv('Summarise long conversations', a.compaction ? 'yes' : 'no'),
      kv('Requests', ['completed', 'failed', 'running', 'queued'].filter((k) => isNum(ic[k]) && (ic[k] > 0 || k === 'completed')).map((k) => fmtInt(ic[k]) + ' ' + k).join(' · ') || 'unavailable'),
      kv('Pending', plural((a.counts && a.counts.pending_deliveries) || 0, 'message') + ' · ' + plural((a.counts && a.counts.pending_controls) || 0, 'control')),
      kv('Agent', copyId(a.id)),
      kv('Current session', copyId(a.instance)),
    ]);
  }

  /* ---------- jobs and sessions ---------- */
  /* ---------- working now ----------
     Every agent, job or session doing something, found by its phase, its live GPU telemetry, or the
     scheduler's content-free account of its native turn: the tool it is running, thinking, writing,
     or waiting on the model. */
  /* OpenCode's built-in tools. `execute` is its Code Mode: a script that calls the agent's MCP tools. */
  const TOOL_WORDS = { shell: 'Running a command', bash: 'Running a command', read: 'Reading a file', write: 'Writing a file', edit: 'Editing a file',
    grep: 'Searching files', glob: 'Finding files', webfetch: 'Fetching a web page', websearch: 'Searching the web',
    subagent: 'Running a subagent', skill: 'Loading a skill', todowrite: 'Updating its plan', execute: 'Running tool code' };
  function toolWords(name) {
    if (!name) return 'Using a tool';
    if (Object.hasOwn(TOOL_WORDS, name)) return TOOL_WORDS[name];
    return 'Using ' + name.replace(/_+/g, ' ');
  }
  function workingNow(data) {
    const items = [];
    const add = (kind, ref, inst) => {
      const live = liveOf(data, inst);
      const state = stateOf(data, ref, inst);
      if (state.group) items.push({ kind, ref, inst, live, state });
    };
    for (const a of data.identities || []) add('agent', a, a.instance);
    for (const c of (data.children && data.children.items) || []) add(isSession(c) ? 'session' : 'job', c, c.id);
    const order = { agent: 0, job: 1, session: 2 };
    const label = (w) => String(w.ref.name || w.ref.title || w.ref.id);
    return items.sort((x, y) => order[x.kind] - order[y.kind] || label(x).localeCompare(label(y)));
  }
  function triggerText(tr, names) {
    if (!tr || !tr.type) return '';
    const who = (id) => names[id] || (id === 'mailbox:dashboard-chat' ? 'you' : 'another agent');
    if (tr.type === 'message.sent') return 'message from ' + who(tr.from);
    if (tr.type === 'telegram.message') return 'Telegram message';
    if (tr.type === 'timer.due') return 'scheduled task';
    if (tr.type.indexOf('ephemeral.') === 0) return (tr.job ? who(tr.job) : 'an agent') + ' ' + tr.type.slice(10).replace(/[._]+/g, ' ');
    return humanType(tr.type).toLowerCase();
  }
  function chatLink(ref, name) {
    const link = el('a', 'btn sm chat-link');
    link.href = '/dashboard/chat?' + new URLSearchParams({to: ref.origin || ref.id});
    link.title = 'Message ' + name;
    link.setAttribute('aria-label', link.title);
    link.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M5 3h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H9l-6 4V5a2 2 0 0 1 2-2Z"/></svg>';
    return link;
  }
  let relativeTimeTicker = 0;
  function renderNow(data) {
    const work = workingNow(data);
    const names = nameIndex(data);
    const cols = [{ h: 'Who', w: '210px' }, { h: 'Working on' }, { h: 'Doing now', w: '270px' }, { h: 'Model', w: '190px' }];
    if (canControl) cols.push({ h: '', w: '136px', r: true });
    const rows = work.map((w) => {
      const r = w.ref;
      const kind = w.kind === 'agent' ? 'agent' : w.kind === 'session' ? 'interactive session' : 'agent for ' + parentLabel(r, names);
      const trig = triggerText(r.trigger, names);
      const task = w.kind === 'agent' ? (trig ? trig.charAt(0).toUpperCase() + trig.slice(1) : '—') : jobTitle(r);
      const taskSub = w.kind === 'agent' ? '' : trig;
      let doSub = '';
      if (w.state.rate) {
        doSub = rateEl(w.inst, 'l2', '');
      } else if (w.state.pfRate) {
        doSub = pfRateEl(w.inst, 'l2', prefillSummary(w.live), '');
      }
      const cells = [cell(t('div', 'l1 who', names[r.id] || 'Agent'), kind), cell(task, taskSub),
        cell(stateEl(w.state), doSub), modelCell(r.backend, r.locality)];
      if (canControl) {
        const acts = el('div', 'actions');
        if (w.kind === 'agent') acts.append(btn('Console', 'sm', () => openViewer({ identity: r.id }), 'Open the native console in a terminal'));
        if (w.kind === 'job') acts.append(btn('View', 'sm', () => openViewer({ job: r.id }), 'Open this agent in a terminal'));
        if (w.kind !== 'session') {
          const transcript = el('a', 'btn sm transcript');
          transcript.href = '/dashboard/transcript?' + new URLSearchParams({to:r.origin || r.id});
          transcript.textContent = 'Transcript';
          acts.append(transcript);
        }
        acts.append(chatLink(r, names[r.id] || 'Agent'));
        cells.push(acts);
      }
      return row(cols, cells, 'live');
    });
    if (!rows.length) rows.push(wideRow(cols, 'No current work reported.', 'empty'));
    swap($('now'), [grid(cols, rows)]);
    // While work is active, keep relative times elsewhere (Upcoming, Activity) current.
    if (work.length && !relativeTimeTicker) relativeTimeTicker = setInterval(() => {
      if (!document.hidden) updateTimes(Date.now() / 1000);
    }, 1000);
    if (!work.length && relativeTimeTicker) { clearInterval(relativeTimeTicker); relativeTimeTicker = 0; }
  }

  /* ---------- lower row ---------- */
  function renderUpcoming(data) {
    const all = data.schedules || [];
    const pending = all.filter((s) => s.enabled && !s.finished).sort((a, b) => (isNum(a.next_due) ? a.next_due : Infinity) - (isNum(b.next_due) ? b.next_due : Infinity));
    const rows = pending.map((s) => {
      const r = el('div', 'row');
      const main = el('div', 'row-main');
      main.append(t('div', 'l1', s.purpose || 'Scheduled reminder', s.purpose));
      main.append(t('div', 'l2', [s.owner, s.label].filter(Boolean).join(' · ')));
      const end = t('div', 'row-end', isNum(s.next_due) ? '' : 'unscheduled', isNum(s.next_due) ? fmtStamp(s.next_due) : '');
      if (isNum(s.next_due)) end.dataset.due = String(s.next_due);
      r.append(main, end);
      return r;
    });
    swap($('upcoming'), rows.length ? rows : [t('div', 'empty-line', 'Nothing scheduled.')]);
  }

  function renderActivity(data) {
    const names = nameIndex(data);
    const subj = subjects(data);
    const recent = (data.lifecycle && data.lifecycle.recent) || [];
    const grouped = [];
    for (const ev of recent) {
      const prev = grouped[grouped.length - 1];
      if (prev && prev.type === ev.type && prev.publisher === ev.publisher && prev.subject === ev.subject) { prev.n += 1; prev.first = ev.at; continue; }
      grouped.push({ type: ev.type, publisher: ev.publisher, subject: ev.subject, at: ev.at, first: ev.at, n: 1 });
    }
    const rows = grouped.map((g) => {
      const r = el('div', 'row');
      const left = el('div', 'ev ' + markerTone(g.type));
      const txt = el('div', 'row-main');
      txt.append(t('div', 'l1', humanType(g.type) + (g.n > 1 ? ' ×' + g.n : '')));
      const who = subj[g.subject]?.name || names[g.subject] || '';
      const pub = names[g.publisher] || (g.publisher === 'mailbox:dashboard-chat' ? 'You' : '');
      txt.append(t('div', 'l2', [who, pub && pub !== who ? pub : ''].filter(Boolean).join(' · ')));
      left.append(el('span', 'dot'), txt);
      const end = ago(g.at, 'row-end times');
      if (g.n > 1) end.dataset.tip = fmtStamp(g.at) + ' (first ' + fmtClock(g.first) + ')';
      r.append(left, end);
      return r;
    });
    swap($('activity'), rows.length ? rows : [t('div', 'empty-line', 'No recent events.')]);
  }

  function renderTotals(data) {
    const m = data.metrics || {};
    const mt = m.available ? m.totals : null;
    const c = data.counts || {};
    const src = c.sources || {};
    const health = data.health || {};
    const rows = [];
    const add = (k, v, sub, tip) => {
      const d = el('div', 'trow');
      const top = el('div', 'kv');
      top.append(el('span', '', k), v instanceof Node ? v : t('b', '', v));
      d.append(top, sub instanceof Node ? sub : t('div', 'l2', sub || ''));
      if (tip) d.title = tip;
      rows.push(d);
    };
    if (mt) {
      add('Requests', fmtInt(mt.requests), [fmtInt(mt.completed) + ' completed', mt.failed ? fmtInt(mt.failed) + ' failed' : '', mt.uncertain ? fmtInt(mt.uncertain) + ' uncertain' : ''].filter(Boolean).join(' · '),
        'Uncertain requests were interrupted before their outcome was recorded.');
      add('Prompt cache reuse', isNum(mt.cache_reuse_ratio) ? fmtPct(mt.cache_reuse_ratio * 100, 1) : 'unavailable', 'share of prompt tokens served from cache');
      add('Request time', isNum(mt.wall_seconds_avg) ? mt.wall_seconds_avg.toFixed(1) + ' s avg' : 'unavailable',
        isNum(mt.first_output_seconds_avg) ? 'first output after ' + mt.first_output_seconds_avg.toFixed(1) + ' s' : '');
      const tok = (mt.tokens && mt.tokens.total) || {};
      add('Tokens processed', fmtCompact(tok.total_tokens), [isNum(tok.cached_tokens) ? fmtCompact(tok.cached_tokens) + ' from cache' : '', isNum(tok.completion_tokens) ? fmtCompact(tok.completion_tokens) + ' generated' : ''].filter(Boolean).join(' · '),
        isNum(tok.total_tokens) ? tok.total_tokens.toLocaleString() + ' tokens' : '');
    } else {
      add('Requests', 'unavailable', 'the runtime reported no request metrics');
    }
    add('Event sources', isNum(src.total) ? (src.healthy || 0) + ' of ' + src.total + ' healthy' : 'unavailable', isNum(src.enabled) ? src.enabled + ' enabled' : '');
    const now = nowOf(data);
    const silent = !isNum(health.last_probe_at) || now - health.last_probe_at > 300;
    const probe = isNum(health.last_probe_at) ? ago(health.last_probe_at, silent ? 'warn' : '', '', undefined, 'b') : t('b', 'warn', 'none recent');
    add('Health probe', probe, silent ? 'the health sidecar may not be running' : '');
    swap($('totals'), rows);
  }

  function renderAll(data) {
    $('ro-pill').hidden = canControl;
    $('global-controls').hidden = !canControl;
    renderSummary(data);
    renderEngine(data);
    renderAgents(data);
    renderNow(data);
    renderUpcoming(data);
    renderActivity(data);
    renderTotals(data);
    if (detailsId && $('dlg-agent').open) fillDetails();
    updateTimes(nowOf(data));
    rateEls = Array.from(document.querySelectorAll('[data-rate]'));
    pfRateEls = Array.from(document.querySelectorAll('[data-pf-rate]'));
    kick();
  }

  /* ---------- dialogs and actions ---------- */
  function populateSelects(targetId) {
    const ids = (lastData && lastData.identities) || [];
    for (const selId of ['msg-to', 'spawn-id']) {
      const sel = $(selId);
      const prev = targetId || sel.value;
      sel.replaceChildren();
      for (const item of ids) {
        const opt = el('option', '', displayName(item.name || item.id));
        opt.value = item.id;
        sel.append(opt);
      }
      if (prev) sel.value = prev;
    }
    const bSel = $('spawn-backend');
    const prevB = bSel.value;
    bSel.replaceChildren();
    const def = el('option', '', 'Agent default');
    def.value = '';
    bSel.append(def);
    const groups = {};
    for (const b of ((lastData && lastData.backends) || [])) {
      const [, provider] = backendParts(b);
      (groups[provider || 'local'] = groups[provider || 'local'] || []).push(b);
    }
    const order = Object.keys(groups).sort((a, b) => (a === 'local' ? -1 : b === 'local' ? 1 : a.localeCompare(b)));
    for (const g of order) {
      const og = document.createElement('optgroup');
      og.label = g;
      for (const b of groups[g]) { const o = el('option', '', lastData.local_models?.[b] ? lastData.local_models[b] + ' · ' + b : backendParts(b)[0]); o.value = b; og.append(o); }
      bSel.append(og);
    }
    if (prevB) bSel.value = prevB;
  }
  function openMessageModal(id) { populateSelects(id); $('msg-text').value = ''; $('dlg-message').showModal(); $('msg-text').focus(); }
  function openSpawnModal(id) { populateSelects(id); $('spawn-text').value = ''; $('dlg-spawn').showModal(); $('spawn-text').focus(); }
  function openSchedModal() {
    const sched = ((lastData && lastData.telemetry) || {}).scheduler || {};
    $('in-chunk').value = isNum(sched.chunk_tokens) ? String(sched.chunk_tokens) : '';
    $('in-read').value = isNum(sched.read_chunk_tokens) ? String(sched.read_chunk_tokens) : '';
    $('in-slice').value = isNum(sched.slice_seconds) ? String(sched.slice_seconds) : '';
    $('sched-msg').className = 'sched-msg t';
    $('sched-msg').textContent = '';
    $('dlg-sched').showModal();
    $('in-chunk').focus();
  }

  async function openViewer(payload) {
    try {
      const res = await fetch('/dashboard/viewer', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (!res.ok) { showToast('Could not open the console (' + res.status + ')', true); return; }
      showToast('Opened console for ' + (nameIndex(lastData)[payload.identity || payload.job] || 'the agent'));
    } catch (err) {
      showToast('Console error: ' + err.message, true);
    }
  }

  async function sendAction(identityId, action) {
    if (!canControl || inflightIds.has(identityId)) return;
    inflightIds.add(identityId);
    if (lastData) renderAgents(lastData);
    try {
      const res = await fetch('/dashboard/control/' + encodeURIComponent(identityId) + '/' + action, {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: crypto.randomUUID() })
      });
      if (res.status === 401) {
        canControl = false;
        showToast('Not authorised; the dashboard is now read-only.', true);
        if (lastData) renderAll(lastData);
        return;
      }
      if (!res.ok) { showToast(action + ' failed (' + res.status + ')', true); return; }
      showToast(action.charAt(0).toUpperCase() + action.slice(1) + ' accepted for ' + identityId);
      await refresh();
    } catch (err) {
      showToast(action + ' error: ' + err.message, true);
    } finally {
      inflightIds.delete(identityId);
      if (lastData) renderAgents(lastData);
    }
  }

  async function sendBulk(endpoint, label) {
    if (!canControl) return;
    if (!confirm(label + '?')) return;
    try {
      const res = await fetch('/dashboard/' + endpoint, {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: crypto.randomUUID() })
      });
      if (!res.ok) { showToast(label + ' failed (' + res.status + ')', true); return; }
      showToast(label + ' accepted');
      await refresh();
    } catch (err) {
      showToast(label + ' error: ' + err.message, true);
    }
  }

  async function submitScheduler(ev) {
    ev.preventDefault();
    if (!canControl || schedBusy) return;
    const msg = $('sched-msg');
    const ct = Number($('in-chunk').value), rt = Number($('in-read').value), ss = Number($('in-slice').value);
    const fail = (text) => { msg.className = 'sched-msg t err'; msg.textContent = text; };
    if (!Number.isInteger(ct) || ct <= 0) return fail('Decode chunk must be a positive integer.');
    if (!Number.isInteger(rt) || rt <= 0) return fail('Prefill batch must be a positive integer.');
    if (!Number.isFinite(ss) || ss <= 0) return fail('Slice must be a positive number.');
    schedBusy = true;
    $('sched-submit').disabled = true;
    msg.className = 'sched-msg t';
    msg.textContent = 'Applying…';
    try {
      const res = await fetch('/dashboard/scheduler', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chunk_tokens: ct, read_chunk_tokens: rt, slice_seconds: ss })
      });
      if (res.status === 401) { canControl = false; fail('Not authorised.'); if (lastData) renderAll(lastData); return; }
      if (!res.ok) return fail('Update failed (' + res.status + ').');
      $('dlg-sched').close();
      showToast('Scheduler updated');
      await refresh();
    } catch (err) {
      fail('Error: ' + err.message);
    } finally {
      schedBusy = false;
      $('sched-submit').disabled = false;
    }
  }

  function scheduleRefresh(delay = 500, fresh = false) {
    if (pollPaused || document.hidden || refreshTimer) return;
    refreshTimer = setTimeout(() => { refreshTimer = null; refresh(fresh); }, delay);
  }

  async function refresh(fresh = true) {
    if (pollPaused) return;
    if (inFlight) { refreshQueued = true; return; }
    inFlight = true;
    try {
      const res = await fetch(fresh ? '/dashboard/data?fresh=1' : '/dashboard/data', { cache: 'no-store' });
      if (res.status === 401) { canControl = false; setConn('err', 'Not authorised'); return; }
      if (!res.ok) { setConn('err', 'Stale · HTTP ' + res.status); return; }
      const data = await res.json();
      canControl=Boolean(data.can_control);
      lastData = data;
      renderAll(data);
      setConn('ok', 'Live · ' + new Date().toLocaleTimeString());
    } catch (err) {
      setConn('err', 'Offline · click to retry');
    } finally {
      inFlight = false;
      if (refreshQueued) { refreshQueued = false; scheduleRefresh(0); }
    }
  }

  /* ---------- wiring ---------- */
  /* Full text of a cut-off line appears on hover; lines that fit show only their own tooltip, if any. */
  document.addEventListener('mouseover', (ev) => {
    const n = ev.target.closest && ev.target.closest('.t');
    if (!n) return;
    const tip = n.dataset.tip || '';
    const cut = n.scrollWidth > n.clientWidth + 1;
    const text = cut ? (tip ? n.textContent + ' — ' + tip : n.textContent) : tip;
    if (text) n.title = text; else n.removeAttribute('title');
  });
  document.addEventListener('click', (ev) => {
    const c = ev.target.closest && ev.target.closest('[data-copy]');
    if (!c) return;
    ev.stopPropagation();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(c.dataset.copy).then(() => showToast('Reference copied')).catch(() => {});
    }
  });

  $('form-sched').addEventListener('submit', submitScheduler);
  $('sched-edit').addEventListener('click', openSchedModal);

  liveBtn.addEventListener('click', () => {
    if (liveBtn.classList.contains('err')) { pollPaused = false; refresh(); return; }
    pollPaused = !pollPaused;
    if (pollPaused) setConn('warn', 'Paused · click to resume');
    else refresh();
  });


  const moreMenu = $('more-menu');
  document.addEventListener('click', (ev) => { if (moreMenu.open && !moreMenu.contains(ev.target)) moreMenu.open = false; });
  $('btn-msg-open').addEventListener('click', () => openMessageModal());
  $('btn-spawn-open').addEventListener('click', () => openSpawnModal());
  let lastReview;
  async function refreshApprovals() {
    const box = $('auth-requests');
    try {
      const res = await fetch('/dashboard/authenticate?receipts=1', {cache:'no-store'});
      if (res.status === 401) {
        lastReview = null;
        box.textContent = 'Open a signed-in dashboard with cointos-dashboard --profile cointel.';
        return;
      }
      if (!res.ok) throw Error();
      const {pending:requests, receipts} = await res.json();
      const ids = requests.map(r => r.id).join(',');
      if (lastReview === ids) return;
      for (const id of (lastReview || '').split(',')) {
        if (receipts[id]) showToast(receipts[id], false);
      }
      lastReview = ids;
      box.textContent = requests.length ? '' :
        'No pending requests. To set up sudo, run cointos-sudo --enroll once in a trusted terminal on the host (SSH works).';
      for (const req of requests) {
        const form = el('form','field');
        const command = el('pre','',req.text);
        command.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere';
        const approve = el('button','btn primary','Approve');
        const deny = el('button','btn','Deny');
        const status = el('span');
        form.append(command,deny,approve,status);
        form.onsubmit = async ev => {
          ev.preventDefault();
          if (!ev.submitter) return;
          approve.disabled = deny.disabled = true;
          try {
            const answer = await fetch('/dashboard/authenticate', {method:'POST',
              headers:{'Content-Type':'application/json'},
              body:JSON.stringify({id:req.id,approve:ev.submitter===approve})});
            if (!answer.ok) throw Error();
            status.textContent = (await answer.json()).result;
            refreshApprovals();
          } catch { status.textContent = 'Could not confirm. Reopen Authenticate to check.'; }
        };
        box.append(form);
      }
    } catch { lastReview = null; box.textContent = 'Could not load pending requests.'; }
  }
  $('btn-auth').addEventListener('click', () => {
    lastReview = null;
    $('auth-requests').textContent = 'Checking pending requests…';
    $('dlg-auth').showModal();
    refreshApprovals();
  });
  setInterval(() => { if ($('dlg-auth').open) refreshApprovals(); }, 2500);
  $('btn-pause-all').addEventListener('click', () => { moreMenu.open = false; sendBulk('pause-all', 'Pause all agents'); });
  $('btn-resume-all').addEventListener('click', () => { moreMenu.open = false; sendBulk('resume-all', 'Resume all agents'); });
  $('btn-discover').addEventListener('click', async () => {
    moreMenu.open = false;
    const b = $('btn-discover');
    b.disabled = true;
    try {
      const res = await fetch('/dashboard/discover-models', { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      showToast(res.ok ? 'Model list refreshed' : 'Discovery failed (' + res.status + ')', !res.ok);
      if (res.ok) await refresh();
    } catch (err) { showToast('Discovery error: ' + err.message, true); }
    finally { b.disabled = false; }
  });

  for (const b of document.querySelectorAll('[data-close]')) {
    b.addEventListener('click', () => $(b.dataset.close).close());
  }
  $('dlg-agent').addEventListener('close', () => { detailsId = null; });

  $('form-message').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const to = $('msg-to').value, text = $('msg-text').value.trim();
    if (!to || !text) return;
    try {
      const res = await fetch('/dashboard/message', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ to, text, id: crypto.randomUUID() })
      });
      if (!res.ok) { showToast('Send failed (' + res.status + ')', true); return; }
      $('dlg-message').close(); showToast('Message queued for ' + to); await refresh();
    } catch (err) { showToast('Message error: ' + err.message, true); }
  });

  $('form-spawn').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const identity = $('spawn-id').value, backend = $('spawn-backend').value || undefined, text = $('spawn-text').value.trim();
    if (!identity || !text) return;
    try {
      const res = await fetch('/dashboard/spawn', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ identity, backend, text, id: crypto.randomUUID() })
      });
      if (!res.ok) { showToast('Could not start the agent. Check your access and retry.', true); return; }
      $('dlg-spawn').close(); showToast('Started an agent for ' + displayName(identity)); await refresh();
    } catch (err) { showToast('Could not confirm that the agent started. Check the agent list.', true); }
  });

  /* Throughput, activity wakes and upper-state changes all arrive pushed over the stream;
     the page only refetches its snapshot when one of those pushes arrives. */
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { refresh(); kick(); }
  });
  setStreamState();
  openStream();
  refresh();
})();
</script>
</body>
</html>
"""
