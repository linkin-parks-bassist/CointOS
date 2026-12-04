"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
import json
import math
import os
import time

import aiohttp
from aiohttp import web

from . import storage as dbs, telemetry

_TERMINAL_CONTROLS = {'applied', 'completed', 'done', 'cancelled', 'refused'}
_TERMINAL_JOB_PHASES = {'complete', 'failed', 'deleted', 'cancelled', 'stopped'}
_TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens')
_METRIC_KEYS = ('requests', 'completed', 'failed', 'uncertain', 'queued',
                'wall_seconds_avg', 'first_output_seconds_avg', 'cache_reuse_ratio',
                'generation_tps_avg', 'prefill_tps_ewma', 'generation_tps_ewma')
_GRANT_KEYS = {'scope', 'mode', 'path', 'access', 'read', 'write', 'execute'}
_COUNT_KEYS = ('queued', 'running', 'completed', 'failed')
# Event-log tail scanned for activity and alerts; the events table has no time index.
_EVENT_TAIL = 5000
_ALERT_WINDOW_SECONDS = 3600
_ALERT_ACKS = 'dashboard_alert_acks'
_STREAM_RETRY_MIN = 0.5
_STREAM_RETRY_MAX = 30.0
_ALERT_MARKERS = ('fail', 'died', 'exhausted', 'unresponsive', 'wedge', 'stall', 'stuck', 'broken',
                  'storm', 'pressure', 'memory.high', 'refusal', 'expired', 'hanging', 'push_lag', 'error')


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


def _schedule_views(sources, cursors):
    schedules = []
    for source in sources:
        if source.get('kind') != 'timer' and not any(key in source for key in ('cron', 'daily', 'every_seconds', 'at')):
            continue
        cursor = cursors.get(source['id'], {})
        due = cursor.get('next', source.get('next_due')) if isinstance(cursor, dict) else None
        finished = isinstance(cursor, dict) and cursor.get('finished') is True
        schedules.append({
            'id': source['id'], 'kind': source.get('kind', 'timer'),
            'enabled': source.get('enabled', True),
            'cron': source.get('cron') if isinstance(source.get('cron'), str) else None,
            'timezone': source.get('timezone') if isinstance(source.get('timezone'), str) else None,
            'next_due': due if type(due) in (int, float) and math.isfinite(due) else None,
            'finished': finished,
        })
    return schedules


def _event_views(tail, now, dismissed=None):
    """Derive recent events, probe liveness, per-subject activity and alert counts from the log tail.

    An alert type dismissed up to time T only counts its events after T.
    """
    dismissed = dismissed or {}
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
        if (now - at <= _ALERT_WINDOW_SECONDS and any(marker in kind for marker in _ALERT_MARKERS)
                and at > dismissed.get(kind, float('-inf'))):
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


def _project_execution(subject, status, backends):
    status = status if isinstance(status, dict) else {}
    backend = subject.get('backend')
    inputs=status.get('requests',[])
    counts=Counter(item.get('state') for item in inputs if isinstance(item,dict))
    return {'input_counts':{label:counts[key] if isinstance(status.get('requests'),list) else None for label,key in (('queued','queued'),('running','running'),('completed','complete'),('failed','failed'))},'desired_phase': subject.get('state', 'unknown'),
            'actual_phase': status.get('phase', 'unknown'), 'runtime_revision': status.get('revision'),
            'exhausted': bool(status.get('instance', {}).get('exhausted')),
            'backend': backend, 'locality': backends.get(backend, {}).get('location', 'unknown')}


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


async def _execution_view(service, runtime, subject, execution_id, backends, sem=None):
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
        }
    if sem is not None:
        async with sem:
            status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    else:
        status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    return _project_execution(subject, status, backends)


async def snapshot(service, runtime):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    now_mono = time.monotonic()
    cached = service.get('_dashboard_cache')
    if cached and (now_mono - cached[0]) < 2.0:
        return cached[1]
    lock = service.setdefault('_dashboard_lock', asyncio.Lock())
    async with lock:
        now_mono = time.monotonic()
        cached = service.get('_dashboard_cache')
        if cached and (now_mono - cached[0]) < 2.0:
            return cached[1]
        result = await _build_snapshot(service, runtime)
        service['_dashboard_cache'] = (time.monotonic(), result)
        return result


async def _build_snapshot(service, runtime):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    with contextlib.closing(dbs.connect(service['root'])) as db:
        identities = dbs.objects(db, 'identities')
        stations = {station['id']: station for station in dbs.objects(db, 'stations')}
        jobs = []
        for row in db.execute("SELECT id, body FROM objects WHERE kind='ephemera'"):
            item = json.loads(row['body'])
            res = item.get('result') if isinstance(item.get('result'), dict) else None
            st = res.get('status') if isinstance(res, dict) and isinstance(res.get('status'), dict) else None
            inst = st.get('instance') if isinstance(st, dict) and isinstance(st.get('instance'), dict) else None
            counts = res.get('input_counts') if isinstance(res, dict) and isinstance(res.get('input_counts'), dict) else None
            jobs.append({
                'id': row['id'], 'name': item.get('name'), 'title': item.get('title'),
                'parent': item.get('parent'), 'station': item.get('station'),
                'created_at': item.get('created_at'), 'state': item.get('state'), 'backend': item.get('backend'),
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
        cursors = {row['id']: json.loads(row['body'])
                   for row in db.execute("SELECT id, body FROM objects WHERE kind='cursors'")}
        # Only the subject id is read from payloads, to time each agent's and job's latest activity.
        tail = list(db.execute(
            "SELECT id, type, at, publisher, CASE WHEN json_valid(payload) THEN "
            "COALESCE(json_extract(payload, '$.job'), json_extract(payload, '$.identity')) END AS subject, "
            "CASE WHEN json_valid(payload) THEN json_extract(payload, '$.execution') END AS execution "
            "FROM events ORDER BY seq DESC LIMIT ?", (_EVENT_TAIL,)))
        delivery_rows = list(db.execute('SELECT target, status, COUNT(*) AS n FROM deliveries GROUP BY target, status'))
        scheduled_jobs = dbs.objects(db, 'scheduled_jobs')
        dismissed = {ack['type']: ack['until'] for ack in dbs.objects(db, _ALERT_ACKS)
                     if isinstance(ack.get('type'), str) and telemetry.number(ack.get('until')) is not None}

    recent, last_probe, last_active, alerts = _event_views(tail, time.time(), dismissed)
    backends = await _runtime_get(service, runtime, 'backends') or {}
    metrics = _metrics(await _runtime_get(service, runtime, 'metrics'))
    subjects = [(identity, identity['instance']) for identity in identities] + [(job, job['id']) for job in jobs]
    sem = asyncio.Semaphore(4)
    observations = await asyncio.gather(*(_execution_view(service, runtime, subject, ident, backends, sem=sem)
                                        for subject, ident in subjects))
    machine = await telemetry.snapshot(service)
    live_instances = machine.get('instances') if isinstance(machine.get('instances'), dict) else {}
    machine = {**machine, 'instances': {
        ident: _merge_instance_telemetry(observed['input_counts'], live_instances.get(ident))
        for (_, ident), observed in zip(subjects, observations)
    }}
    executions = {ident: observed for (_, ident), observed in zip(subjects, observations)}
    deliveries, pending_by_target = Counter(), Counter()
    for row in delivery_rows:
        deliveries[row['status']] += row['n']
        if row['status'] == 'pending':
            pending_by_target[row['target']] += row['n']
    pending_controls = [control for control in controls if control.get('state', 'pending') not in _TERMINAL_CONTROLS]
    pending_by_identity = Counter(control.get('identity') for control in pending_controls)
    children, children_by_parent = [], {}
    for job in jobs:
        child = {'id': job['id'], 'name': job.get('name'), 'title': job.get('title'),
                 'parent': job.get('parent'), 'station': job.get('station'),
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
            'last_active': _latest_activity(last_active, ident, identity['instance']),
            'compaction': identity.get('compaction', True), 'station': identity['station'],
            'station_grants': _station_grants(stations.get(identity['station']), identity['station']),
            'children': own_children,
            'counts': {'pending_deliveries': pending_by_target[ident],
                       'pending_controls': pending_by_identity[ident], 'children': len(own_children)},
        })
    schedules = _schedule_views(sources, cursors)
    backends_list = sorted(backends.keys()) if isinstance(backends, dict) else []
    return {
        'generated_at': time.time(), 'identities': views, 'telemetry':machine,
        'backends': backends_list,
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


def dismiss_alerts(service, body):
    """Hide the named alert types' events up to `until` (default now); later events show again."""
    types = body.get('types') if isinstance(body, dict) else None
    if (not isinstance(types, list) or not types or len(types) > 64
            or any(not isinstance(kind, str) or not kind or len(kind) > 128 for kind in types)):
        raise ValueError('types must be a nonempty list of alert event types')
    now = time.time()
    until = telemetry.number(body.get('until'))
    until = now if until is None else min(until, now)
    with dbs.transaction(service['root']) as db:
        for kind in types:
            dbs.put(db, _ALERT_ACKS, kind, {'id': kind, 'type': kind, 'until': until})
    service.pop('_dashboard_cache', None)
    return {'dismissed': types, 'until': until}


def _throughput_view(raw):
    """Whitelist the scheduler's decode accumulators: numbers keyed by instance id."""
    raw = raw if isinstance(raw, dict) else {}
    items = raw.get('instances') if isinstance(raw.get('instances'), dict) else {}
    return {'tau_seconds': telemetry.number(raw.get('tau_seconds')), 'now': telemetry.number(raw.get('now')),
            'instances': {ident: {'tokens': telemetry.number(item.get('tokens')), 'at': telemetry.number(item.get('at'))}
                          for ident, item in items.items()
                          if isinstance(ident, str) and ident and isinstance(item, dict)
                          and telemetry.number(item.get('tokens')) is not None and telemetry.number(item.get('at')) is not None}}


async def stream(service, request):
    """Relay the scheduler's pushed decode-throughput accumulators to the browser as server-sent events.

    Nothing is polled. The scheduler writes when tokens arrive and otherwise
    sends keepalives. If the scheduler's stream is down, the browser connection
    stays open, gets an `offline` event, and the relay retries upstream with
    capped exponential backoff.
    """
    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store'})
    await response.prepare(request)
    await response.write(b'retry: 2000\n\n')
    url = service['config']['scheduler_url'].rstrip('/') + '/telemetry/stream'
    headers = {'Authorization': 'Bearer ' + service['runtime_token']}
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=45)
    delay = _STREAM_RETRY_MIN
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while not service.get('closing'):
                try:
                    async with session.get(url, headers=headers) as upstream:
                        if upstream.status == 200:
                            delay = _STREAM_RETRY_MIN
                            async for line in upstream.content:
                                if line.startswith(b'data: '):
                                    view = _throughput_view(json.loads(line[6:]))
                                    await response.write(('data: ' + json.dumps(view) + '\n\n').encode())
                                elif line.startswith(b':'):
                                    await response.write(b': keepalive\n\n')
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    pass
                await response.write(b'event: offline\ndata: {}\n\n')
                await asyncio.sleep(delay)
                delay = min(delay * 2, _STREAM_RETRY_MAX)
    except (ConnectionError, asyncio.CancelledError):
        pass  # the browser went away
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
  height:30px;padding:0 11px;border-radius:7px;border:1px solid var(--line-2);background:var(--panel);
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
  grid-template-columns:auto minmax(0,1fr) 184px 292px;align-items:center;gap:14px;}
.brand{font-weight:760;letter-spacing:-.02em;font-size:15px;}
.summary{color:var(--ink-2);}
.conn{display:flex;align-items:center;gap:7px;width:100%;height:28px;padding:0 11px;border-radius:999px;cursor:pointer;
  border:1px solid var(--line-2);background:var(--panel);font-size:12.5px;font-weight:600;color:var(--ink-2);}
.conn.ok{color:var(--live);border-color:var(--live-line);background:var(--live-bg);}
.conn.warn{color:var(--warn);border-color:var(--warn-line);background:var(--warn-bg);}
.conn.err{color:var(--fault);border-color:var(--fault-line);background:var(--fault-bg);}
.conn .t{flex:1;text-align:left;}
.ctl{display:flex;align-items:center;justify-content:flex-end;gap:6px;width:292px;}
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

/* Attention */
.attn{height:136px;display:flex;flex-direction:column;}
.attn-head{height:36px;flex:none;display:flex;align-items:center;gap:10px;padding:0 8px 0 14px;border-bottom:1px solid var(--line);}
.attn-head h2{font-size:13.5px;flex:1;}
.attn-list{flex:1;}
.att{height:33px;display:flex;align-items:center;gap:10px;padding:0 8px 0 14px;border-bottom:1px solid var(--line);}
.att b{flex:0 1 auto;max-width:46%;font-weight:640;}
.att .att-detail{flex:1 1 0;color:var(--ink-2);}
.att .acts{flex:none;display:flex;gap:4px;}
.att.fault{background:var(--fault-bg);}
.att.fault .dot,.att.fault b{color:var(--fault);}
.att.warn{background:var(--warn-bg);}
.att.warn .dot{color:var(--warn);}
.att.info .dot{color:var(--ink-3);}
.att-clear{height:33px;display:flex;align-items:center;padding:0 14px;color:var(--ink-3);}

/* Local inference */
.engine{height:316px;display:grid;grid-template-columns:minmax(0,1fr) 340px;}
.eng-main{padding:16px 20px;min-width:0;display:grid;grid-template-rows:18px 42px 20px 98px 92px;row-gap:3px;}
.eng-eyebrow{display:flex;align-items:center;justify-content:space-between;gap:12px;}
.stream-state{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--ink-3);width:150px;justify-content:flex-end;}
.stream-state.ok{color:var(--live);}
.stream-state.err{color:var(--warn);}
.big{display:flex;align-items:baseline;gap:8px;font-size:36px;line-height:42px;font-weight:720;letter-spacing:-.03em;color:var(--ink-3);}
.big.live{color:var(--live);}
.big-num{display:inline-block;width:4.9ch;}
.big .unit{font-size:15px;font-weight:550;letter-spacing:0;color:var(--ink-3);}
.eng-sub{color:var(--ink-2);line-height:20px;}
.spark-box{display:flex;flex-direction:column;}
.spark-wrap{position:relative;height:76px;}
.spark{position:absolute;inset:0;width:100%;height:100%;display:block;overflow:visible;}
.spark-area{fill:var(--live-bg);}
.spark-line{fill:none;stroke:var(--live);stroke-width:1.6;stroke-linejoin:round;stroke-linecap:round;}
.spark-base{stroke:var(--line-2);stroke-width:1;}
.spark-top{stroke:var(--line);stroke-width:1;stroke-dasharray:3 4;}
.spark-max{position:absolute;left:0;top:-2px;font-size:11px;line-height:12px;color:var(--ink-3);background:rgba(255,255,255,.85);padding-right:4px;}
.spark-cap{height:22px;display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:12px;color:var(--ink-3);}
.lanes{height:92px;border-top:1px solid var(--line);}
.lane{height:30px;display:grid;grid-template-columns:minmax(0,1.3fr) 128px 92px minmax(0,1.7fr);gap:12px;align-items:center;border-bottom:1px solid var(--line);}
.lane-name{font-weight:620;}
.lane-rate{font-weight:600;color:var(--live);text-align:right;}
.lane-rate.muted{color:var(--ink-3);font-weight:500;}
.lane-nums{color:var(--ink-2);font-size:13px;}
.lane-empty{height:30px;display:flex;align-items:center;color:var(--ink-3);}
.eng-side{border-left:1px solid var(--line);background:var(--sunk);padding:16px 20px;display:flex;flex-direction:column;gap:12px;min-width:0;}
.gauge-top{height:18px;display:flex;align-items:center;justify-content:space-between;gap:10px;}
.gauge-k{font-size:12.5px;color:var(--ink-3);flex:none;}
.gauge-top .link{font-size:12.5px;flex:none;}
.gauge-v{font-weight:650;text-align:right;}
.bar{height:6px;border-radius:3px;background:var(--line);margin-top:6px;overflow:hidden;}
.bar > i{display:block;height:100%;width:0;background:var(--ink-2);border-radius:3px;transition:width .3s;}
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
.grid tr.group td{height:30px;background:var(--sunk);font-size:12.5px;font-weight:620;color:var(--ink-2);}
.grid tr.group .muted{font-weight:500;}
.grid tr.empty td{height:48px;color:var(--ink-3);}
.cell{min-width:0;}
.agent-name{appearance:none;border:0;background:none;padding:0;cursor:pointer;font-weight:660;font-size:14.5px;text-align:left;
  display:block;max-width:100%;line-height:18px;}
.agent-name:hover{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--line-2);}
.actions{display:flex;gap:5px;justify-content:flex-end;}
.copy-id{font:500 11.5px/18px var(--mono);color:var(--ink-3);cursor:pointer;border-radius:4px;padding:0 3px;}
.copy-id:hover{background:var(--line);color:var(--ink);}
#agents-body{height:232px;}
.work{height:444px;display:flex;flex-direction:column;}
.work .tbl{flex:1;}
.work-foot{height:34px;flex:none;border-top:1px solid var(--line);padding:0 12px;display:flex;align-items:center;font-size:12.5px;color:var(--ink-3);}
.work-tools{display:flex;align-items:center;gap:6px;width:340px;justify-content:flex-end;}
.search{width:260px;height:28px;padding:0 10px;border:1px solid var(--line-2);border-radius:7px;background:var(--panel);font-size:13px;}

/* Lower row */
.lower{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr) minmax(0,.9fr);gap:16px;}
.lower .panel{height:340px;display:flex;flex-direction:column;}
.p-head{height:40px;flex:none;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:0 16px;border-bottom:1px solid var(--line);}
.p-head h2{flex:none;}
.p-head .eyebrow{text-align:right;}
.p-body{flex:1;padding:0 16px;}
.p-foot{height:30px;flex:none;display:flex;align-items:center;padding:0 16px;border-top:1px solid var(--line);font-size:12.5px;color:var(--ink-3);}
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
        <button id="btn-msg-open" type="button" class="btn sm">Message</button>
        <button id="btn-spawn-open" type="button" class="btn sm">Spawn job</button>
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
  <section class="panel attn" aria-labelledby="attn-title">
    <div class="attn-head">
      <h2 id="attn-title" class="t">Needs attention<span id="attn-count" class="count"></span></h2>
      <button id="btn-dismiss-all" type="button" class="btn sm quiet" style="visibility:hidden">Dismiss all alerts</button>
    </div>
    <div id="attention" class="attn-list scroll" aria-live="polite"></div>
  </section>

  <section class="panel engine" aria-labelledby="engine-title">
    <div class="eng-main">
      <div class="eng-eyebrow">
        <span id="engine-title" class="eyebrow t">Local inference</span>
        <span id="stream-state" class="stream-state err" title="Decode throughput is pushed by the scheduler as tokens are generated">
          <span class="dot"></span><span id="stream-text" class="t">connecting</span>
        </span>
      </div>
      <div id="tps" class="big" title="Live decode throughput: generated tokens per wall-clock second, smoothed over time. It falls towards zero when nothing decodes, and agents sharing the GPU in time slices split it rather than each adding their own speed.">
        <span id="tps-num" class="big-num">—</span><span class="unit">tok/s decode</span>
      </div>
      <div id="eng-sub" class="eng-sub"></div>
      <div class="spark-box">
        <div class="spark-wrap">
          <svg class="spark" viewBox="0 0 600 76" preserveAspectRatio="none" aria-hidden="true">
            <line class="spark-top" x1="0" y1="6.5" x2="600" y2="6.5" vector-effect="non-scaling-stroke"></line>
            <line class="spark-base" x1="0" y1="75.5" x2="600" y2="75.5" vector-effect="non-scaling-stroke"></line>
            <path id="spark-area" class="spark-area" d=""></path>
            <path id="spark-line" class="spark-line" d="" vector-effect="non-scaling-stroke"></path>
          </svg>
          <span id="spark-max" class="spark-max"></span>
        </div>
        <div class="spark-cap"><span id="spark-cap" class="t">Decode throughput, last 2 min</span><span>now</span></div>
      </div>
      <div id="lanes" class="lanes scroll"></div>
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

  <section aria-labelledby="agents-title">
    <div class="sec-head"><h2 id="agents-title" class="t">Agents<span id="agents-count" class="count"></span></h2></div>
    <div class="panel tbl" id="agents-body"></div>
  </section>

  <section id="work-section" aria-labelledby="work-title">
    <div class="sec-head">
      <h2 id="work-title" class="t">Jobs and sessions<span id="work-count" class="count"></span></h2>
      <div class="work-tools">
        <button id="work-clear" type="button" class="btn sm quiet" style="visibility:hidden">Clear</button>
        <input id="work-search" class="search" type="search" placeholder="Search all jobs, including finished" aria-label="Search jobs and sessions">
      </div>
    </div>
    <div class="panel work">
      <div id="work" class="tbl"></div>
      <div id="work-foot" class="work-foot t"></div>
    </div>
  </section>

  <div class="lower">
    <section class="panel" aria-labelledby="upcoming-title">
      <div class="p-head"><h2 id="upcoming-title">Upcoming</h2><span id="upcoming-count" class="eyebrow t"></span></div>
      <div id="upcoming" class="p-body scroll"></div>
      <div id="upcoming-foot" class="p-foot t"></div>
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
    <div class="dlg-head"><h3>Spawn a job</h3><button type="button" class="btn sm quiet" data-close="dlg-spawn">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="spawn-id">Parent agent</label><select id="spawn-id" required></select></div>
      <div class="field"><label for="spawn-backend">Model</label><select id="spawn-backend"></select></div>
      <div class="field"><label for="spawn-text">Task</label><textarea id="spawn-text" placeholder="One-shot task for the job" required></textarea></div>
    </div>
    <div class="dlg-foot">
      <button type="button" class="btn" data-close="dlg-spawn">Cancel</button>
      <button type="submit" class="btn primary">Spawn</button>
    </div>
  </form>
</dialog>

<div id="toast" class="toast" role="status" aria-live="polite"></div>

<script>
(() => {
  let canControl = false;
  let pollTimer = null;
  let pollPaused = false;
  let inFlight = false;
  let lastData = null;
  let workQuery = '';
  let toastTimer = null;
  let detailsId = null;
  let schedBusy = false;
  const inflightIds = new Set();
  const dismissedNow = new Map();
  const sigs = new WeakMap();
  const SAMPLE_SECONDS = 3;
  const WINDOW_SECONDS = 120;
  const ALERT_MARKERS = ['fail', 'died', 'exhausted', 'unresponsive', 'wedge', 'stall', 'stuck', 'broken',
    'storm', 'pressure', 'memory.high', 'refusal', 'expired', 'hanging', 'push_lag', 'error'];
  const FAULT_MARKERS = ['fail', 'died', 'wedge', 'broken', 'exhausted', 'error'];
  const TERMINAL = ['complete', 'stopped', 'deleted', 'failed', 'cancelled'];
  const SPEED_HELP = 'Typical speed: weighted average over completed requests, with 25% weight on each new sample. ' +
    'Prefill counts new prompt tokens per second; decode counts generated tokens per second.';
  const LIVE_HELP = 'Live share of decode throughput: this agent’s generated tokens per wall-clock second, smoothed over time.';

  const $ = (id) => document.getElementById(id);
  const liveBtn = $('live-btn');
  const connDot = $('conn-dot');
  const connText = $('conn-text');
  const workSearch = $('work-search');
  const workClear = $('work-clear');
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
  function shortId(id) {
    if (!id || typeof id !== 'string') return 'unknown';
    return id.length <= 18 ? id : id.slice(0, 10) + '…' + id.slice(-4);
  }
  function plural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }
  function showToast(msg, isErr) {
    toastEl.textContent = msg;
    toastEl.className = 'toast show' + (isErr ? ' err' : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.className = 'toast'; }, 3400);
  }
  /* A relative time whose text is refreshed in place, so re-renders that only move the clock change nothing else. */
  function ago(ts, cls, pre, post) {
    if (!isNum(ts)) return t('div', cls, (pre || '') + 'unknown');
    const n = t('div', cls, '', fmtStamp(ts));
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
    const s = el('span', 'copy-id', shortId(id));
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
    if (FAULT_MARKERS.some((m) => type.includes(m))) return 'fault';
    if (ALERT_MARKERS.some((m) => type.includes(m))) return 'warn';
    return '';
  }
  function humanType(type) {
    const s = String(type || 'unknown').replace(/^execution[.]/, '').replace(/^ephemeral[.]/, 'job ').replace(/[._]+/g, ' ');
    return s.charAt(0).toUpperCase() + s.slice(1);
  }
  function backendParts(b) {
    if (!b) return ['none', ''];
    const i = b.indexOf('/');
    return i < 0 ? [b, ''] : [b.slice(i + 1), b.slice(0, i)];
  }
  function modelCell(backend, locality) {
    const [model, provider] = backendParts(backend);
    if (model === 'default' && provider) return cell(provider, 'default model');
    return cell(model, provider || (locality === 'local' ? 'this machine' : ''));
  }

  /* ---------- live decode throughput ----------
     The scheduler pushes, whenever tokens arrive (at most every 100 ms), each instance's
     time-decayed token count: tokens decay as exp(-dt/tau) and the rate is count/tau, an
     exponential moving average over wall-clock time. Between pushes the page decays the same
     state itself, so the curve falls smoothly towards zero when nothing decodes, with no
     requests at all. Animation runs only while there is movement to draw. */
  const live = { tau: 2, inst: {}, knots: [], connected: false, known: false, lastNonzero: null };
  let rateEls = [];
  let rafId = 0;
  let lastDraw = 0;
  let stream = null;

  function instRate(id, now) {
    const x = live.inst[id];
    return x ? x.tokens * Math.exp(-Math.max(0, now - x.at) / live.tau) / live.tau : 0;
  }
  function totalRate(now) {
    let s = 0;
    for (const id in live.inst) s += instRate(id, now);
    return s;
  }
  function rateAt(time) {
    const k = live.knots;
    if (!k.length || time < k[0].t) return null;
    let lo = 0, hi = k.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (k[mid].t <= time) lo = mid; else hi = mid - 1;
    }
    return k[lo].s * Math.exp(-(time - k[lo].t) / live.tau) / live.tau;
  }
  function niceCeil(v) {
    for (const s of [10, 20, 30, 50, 75, 100, 150, 200, 300, 500, 750, 1000]) if (v <= s) return s;
    return Math.ceil(v / 500) * 500;
  }
  function drawLive() {
    const now = Date.now() / 1000;
    const total = totalRate(now);
    if (total >= 0.05) live.lastNonzero = now;
    $('tps-num').textContent = live.known ? total.toFixed(1) : '—';
    $('tps').className = 'big' + (total >= 0.05 ? ' live' : '');
    for (const n of rateEls) {
      const r = instRate(n.dataset.rate, now);
      n.textContent = r >= 0.05 ? fmtRate(r) : (n.dataset.idle || '');
    }
    const N = 240, w = 600, h = 76, top = 6;
    const pts = [];
    let peak = 0;
    for (let i = 0; i <= N; i++) {
      const v = rateAt(now - WINDOW_SECONDS + (i / N) * WINDOW_SECONDS);
      if (v === null) continue;
      if (v > peak) peak = v;
      pts.push([i / N * w, v]);
    }
    const scale = niceCeil(Math.max(peak, 1) * 1.08);
    const line = $('spark-line'), area = $('spark-area');
    if (pts.length < 2) {
      line.setAttribute('d', '');
      area.setAttribute('d', '');
    } else {
      const xy = pts.map((p) => p[0].toFixed(1) + ',' + (h - Math.min(1, p[1] / scale) * (h - top)).toFixed(1));
      const d = 'M' + xy.join(' L');
      line.setAttribute('d', d);
      area.setAttribute('d', d + ' L' + pts[pts.length - 1][0].toFixed(1) + ',' + h + ' L' + pts[0][0].toFixed(1) + ',' + h + ' Z');
    }
    $('spark-max').textContent = scale + ' tok/s';
    $('spark-cap').textContent = 'Decode throughput, last 2 min · ' + (peak >= 0.05 ? 'peak ' + fmtRate(peak) : 'no decoding');
  }
  function frame(ts) {
    rafId = 0;
    if (ts - lastDraw >= 66) { lastDraw = ts; drawLive(); }
    const now = Date.now() / 1000;
    const moving = totalRate(now) >= 0.005 || (live.lastNonzero !== null && now - live.lastNonzero <= WINDOW_SECONDS + 1);
    if (moving) kick(); else drawLive();
  }
  function kick() {
    if (!rafId && !document.hidden) rafId = requestAnimationFrame(frame);
  }
  function setStreamState() {
    $('stream-state').className = 'stream-state ' + (live.connected ? 'ok' : 'err');
    $('stream-text').textContent = live.connected ? 'live from the scheduler' : 'scheduler stream offline';
  }
  function openStream() {
    if (stream) return;
    stream = new EventSource('/dashboard/stream');
    stream.addEventListener('offline', () => { live.connected = false; setStreamState(); });
    stream.onerror = () => { live.connected = false; setStreamState(); };
    stream.onmessage = (ev) => {
      let d;
      try { d = JSON.parse(ev.data); } catch (err) { return; }
      if (!d || !isNum(d.tau_seconds) || d.tau_seconds <= 0 || !isNum(d.now)) return;
      const local = Date.now() / 1000;
      const offset = local - d.now;
      live.tau = d.tau_seconds;
      const inst = {};
      let s = 0;
      for (const [id, x] of Object.entries(d.instances || {})) {
        if (!x || !isNum(x.tokens) || !isNum(x.at)) continue;
        const at = x.at + offset;
        inst[id] = { tokens: x.tokens, at: at };
        s += x.tokens * Math.exp(-Math.max(0, local - at) / live.tau);
      }
      live.inst = inst;
      live.knots.push({ t: local, s: s });
      let i = 0;
      while (i + 1 < live.knots.length && live.knots[i + 1].t <= local - WINDOW_SECONDS - 1) i++;
      if (i) live.knots.splice(0, i);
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

  /* ---------- derived state ---------- */
  function liveOf(data, inst) {
    const x = ((data.telemetry || {}).instances || {})[inst];
    return x && x.active ? x : null;
  }
  function livePhase(x) {
    if (!x) return null;
    if (isNum(x.reading) && x.reading > 0) return 'prefill';
    if (isNum(x.generated_tokens) && x.generated_tokens > 0) return 'decode';
    if (isNum(x.running) && x.running > 0) return 'prefill';
    if (isNum(x.queued) && x.queued > 0) return 'queued';
    return 'active';
  }
  function stateOf(data, s, inst) {
    const x = liveOf(data, inst);
    const lp = livePhase(x);
    const p = s.actual_phase || 'unknown';
    if (s.exhausted) return { label: 'Exhausted', tone: 'fault' };
    if (lp === 'decode') return { label: 'Decoding', tone: 'live', pulse: true, rate: inst };
    if (lp === 'prefill') return { label: 'Prefilling', tone: 'live', pulse: true, detail: isNum(x.prompt_tokens) ? fmtCompact(x.prompt_tokens) + ' token prompt' : '' };
    if (lp === 'queued') return { label: 'Waiting for GPU', tone: 'live' };
    if (p === 'running' || lp === 'active') return { label: 'Running', tone: 'live', pulse: true };
    if (p === 'queued') return { label: 'Queued', tone: 'live' };
    if (p === 'idle') return { label: 'Idle', tone: 'idle', hollow: true };
    if (p === 'active') return { label: 'Open', tone: 'idle' };
    if (p === 'creating') return { label: 'Starting', tone: 'idle' };
    if (p === 'paused') return { label: 'Paused', tone: 'warn', hollow: true };
    if (p === 'interrupted') return { label: 'Interrupted', tone: 'warn' };
    if (p === 'complete') return { label: 'Complete', tone: 'done', hollow: true };
    if (p === 'stopped') return { label: 'Stopped', tone: 'done', hollow: true };
    if (p === 'deleted') return { label: 'Deleted', tone: 'done', hollow: true };
    if (p === 'failed') return { label: 'Failed', tone: 'fault' };
    return { label: p === 'unknown' ? 'Unknown' : p, tone: 'warn' };
  }
  function stateEl(st) {
    const s = el('div', 'state ' + st.tone);
    s.append(el('span', 'dot' + (st.pulse ? ' pulse' : '') + (st.hollow ? ' hollow' : '')), t('span', '', st.label));
    return s;
  }
  function stateCell(st, fallback) {
    if (st.rate) return cell(stateEl(st), rateEl(st.rate, 'l2', 'decoding'));
    return cell(stateEl(st), st.detail || fallback || '');
  }
  function isWorking(data, c) {
    return c.actual_phase === 'running' || c.actual_phase === 'queued' || Boolean(liveOf(data, c.id));
  }
  function isSession(c) { return c.actual_phase === 'active'; }
  function nameIndex(data) {
    const idx = {};
    for (const a of data.identities || []) idx[a.id] = a.name || a.id;
    return idx;
  }
  function parentLabel(c, names) {
    if (c.parent === '__interactive__') return 'interactive session';
    if (c.parent === '__standalone__') return 'standalone';
    return names[c.parent] || c.parent || 'none';
  }
  function jobTitle(c) { return c.title || c.name || 'Untitled job'; }
  function subjects(data) {
    const map = {};
    for (const a of data.identities || []) map[a.instance] = { name: a.name || a.id, kind: 'agent', locality: a.locality, ref: a };
    for (const c of (data.children && data.children.items) || []) map[c.id] = { name: jobTitle(c), kind: 'job', locality: c.locality, ref: c };
    return map;
  }
  function visibleAlerts(data) {
    return ((data.health || {}).alerts || []).filter((a) => !(dismissedNow.has(a.type) && a.last_at <= dismissedNow.get(a.type)));
  }

  /* ---------- connection ---------- */
  function setConn(state, text) {
    liveBtn.className = 'conn ' + state;
    connDot.className = 'dot' + (state === 'ok' && !pollPaused ? ' pulse' : '');
    connText.textContent = text;
  }

  /* ---------- attention ---------- */
  function attentionItems(data) {
    const items = [];
    const now = nowOf(data);
    const tel = data.telemetry || {};
    const sched = tel.scheduler || {};
    const mem = tel.memory || {};
    const host = tel.host || {};
    const counts = data.counts || {};
    const runtimeUp = Boolean(sched.available);
    if (!runtimeUp) {
      items.push({ tone: 'fault', title: 'Scheduler runtime is not responding.', detail: 'Agent states, speeds and GPU telemetry are unknown until it answers.' });
    }
    for (const a of data.identities || []) {
      const name = a.name || a.id;
      const p = a.actual_phase;
      if (a.exhausted) {
        items.push({ tone: 'fault', title: name + ' is exhausted.', detail: 'Its runtime instance reports exhaustion.', acts: canControl ? [['Open console', () => openViewer({ identity: a.id })]] : [] });
      } else if (a.desired_phase === 'active' && (p === 'stopped' || p === 'failed' || p === 'deleted')) {
        items.push({ tone: 'fault', title: name + ' is ' + p + '.', detail: 'It is meant to be running.', acts: canControl ? [['Resume', () => sendAction(a.id, 'resume')]] : [] });
      } else if (runtimeUp && p === 'unknown') {
        items.push({ tone: 'warn', title: name + ' has an unknown state.', detail: 'The runtime did not report its instance.' });
      }
      const pending = (a.counts && a.counts.pending_deliveries) || 0;
      if (pending > 0 && p !== 'running' && !liveOf(data, a.instance)) {
        items.push({ tone: 'warn', title: plural(pending, 'message') + ' waiting for ' + name + '.', detail: 'It is not running, so they are not being consumed.' });
      }
    }
    if (isNum(mem.headroom_bytes) && mem.headroom_bytes < 0) {
      items.push({ tone: 'fault', title: 'GPU admission headroom is negative (' + fmtBytes(mem.headroom_bytes) + ').', detail: 'New local work cannot be admitted.' });
    } else if (isNum(mem.headroom_bytes) && mem.headroom_bytes < 4 * 1024 ** 3) {
      items.push({ tone: 'warn', title: 'GPU admission headroom is low (' + fmtBytes(mem.headroom_bytes) + ').', detail: '' });
    }
    if (isNum(host.gpu_temp_c) && host.gpu_temp_c >= 90) {
      items.push({ tone: 'warn', title: 'GPU is at ' + host.gpu_temp_c.toFixed(0) + '°C.', detail: '' });
    }
    const unhealthy = counts.sources && counts.sources.unhealthy;
    if (unhealthy > 0) items.push({ tone: 'warn', title: plural(unhealthy, 'event source') + ' failing.', detail: 'Their triggers are not being delivered.' });
    const overdue = (data.schedules || []).filter((s) => s.enabled && !s.finished && isNum(s.next_due) && s.next_due < now - 120)
      .sort((a, b) => a.next_due - b.next_due);
    if (overdue.length) {
      items.push({ tone: 'warn', title: plural(overdue.length, 'schedule') + ' overdue.',
        detail: overdue.slice(0, 3).map((s) => s.id).join(', ') + (overdue.length > 3 ? ' and ' + (overdue.length - 3) + ' more' : '') + ' · oldest by ' + fmtDur(now - overdue[0].next_due) });
    }
    const failedJobs = ((data.children && data.children.items) || []).filter((c) => c.actual_phase === 'failed' && (c.last_active || c.created_at || 0) > now - 86400);
    if (failedJobs.length) {
      items.push({ tone: 'warn', title: plural(failedJobs.length, 'job') + ' failed in the last day.', detail: failedJobs.slice(0, 3).map(jobTitle).join(', '),
        acts: [['Show', () => setWorkQuery('failed')]] });
    }
    const health = data.health || {};
    for (const a of visibleAlerts(data)) {
      items.push({ tone: markerTone(a.type) === 'fault' ? 'fault' : 'warn', title: humanType(a.type) + (a.count > 1 ? ' ×' + a.count : ''),
        at: a.last_at, atPre: 'health alert · latest ', atPost: ' ago', acts: canControl ? [['Dismiss', () => dismissAlerts([a])]] : [] });
    }
    if (!isNum(health.last_probe_at)) {
      items.push({ tone: 'warn', title: 'No health probe in recent events.', detail: 'The health sidecar may not be running.' });
    } else if (now - health.last_probe_at > 300) {
      items.push({ tone: 'warn', title: 'Health sidecar silent for ' + fmtDur(now - health.last_probe_at) + '.', detail: 'Its last probe was at ' + fmtStamp(health.last_probe_at) + '.' });
    }
    if ((counts.pending_controls || 0) > 0) {
      items.push({ tone: 'info', title: plural(counts.pending_controls, 'control command') + ' waiting to apply.', detail: '' });
    }
    const rank = { fault: 0, warn: 1, info: 2 };
    return items.sort((a, b) => rank[a.tone] - rank[b.tone]);
  }

  function renderAttention(data) {
    const items = attentionItems(data);
    const alerts = visibleAlerts(data);
    $('attn-count').textContent = items.length ? String(items.length) : '';
    $('btn-dismiss-all').style.visibility = canControl && alerts.length > 1 ? 'visible' : 'hidden';
    if (!items.length) {
      swap($('attention'), [t('div', 'att-clear', 'Nothing needs attention.')]);
      return;
    }
    swap($('attention'), items.map((it) => {
      const r = el('div', 'att ' + it.tone);
      r.append(el('span', 'dot'), t('b', '', it.title));
      r.append(isNum(it.at) ? ago(it.at, 'att-detail', it.atPre, it.atPost) : t('span', 'att-detail', it.detail || ''));
      if (it.acts && it.acts.length) {
        const acts = el('span', 'acts');
        for (const [label, fn] of it.acts) acts.append(btn(label, 'sm', fn));
        r.append(acts);
      }
      return r;
    }));
  }

  /* ---------- header summary ---------- */
  function renderSummary(data) {
    const parts = [];
    const ids = data.identities || [];
    const busy = ids.filter((a) => a.actual_phase === 'running' || liveOf(data, a.instance));
    if (busy.length) parts.push(busy.map((a) => (a.name || a.id) + ' ' + stateOf(data, a, a.instance).label.toLowerCase()).join(', '));
    else if (ids.length) parts.push(ids.length === 1 ? 'Agent idle' : 'All ' + ids.length + ' agents idle');
    const items = (data.children && data.children.items) || [];
    const working = items.filter((c) => isWorking(data, c)).length;
    if (working) parts.push(plural(working, 'job') + ' running');
    const sessions = items.filter(isSession).length;
    if (sessions) parts.push(plural(sessions, 'session') + ' open');
    $('summary').textContent = parts.join(' · ');
  }

  /* ---------- local inference ---------- */
  function renderEngine(data) {
    const tel = data.telemetry || {};
    const host = tel.host || {};
    const mem = tel.memory || {};
    const sched = tel.scheduler || {};
    const subj = subjects(data);
    const names = nameIndex(data);
    const lanes = Object.entries(tel.instances || {})
      .filter(([id, x]) => x && x.active && !(subj[id] && subj[id].locality === 'hosted'))
      .sort((a, b) => String(subj[a[0]] ? subj[a[0]].name : a[0]).localeCompare(String(subj[b[0]] ? subj[b[0]].name : b[0])));
    const phases = lanes.map(([, x]) => livePhase(x));

    let sub;
    if (!sched.available) {
      sub = t('div', '', 'Scheduler runtime unavailable');
    } else if (lanes.length) {
      const queued = phases.filter((p) => p === 'queued').length;
      const prefilling = phases.filter((p) => p === 'prefill').length;
      sub = t('div', '', plural(lanes.length - queued, 'request') + ' on the GPU' + (prefilling ? ' · ' + prefilling + ' prefilling' : '') + (queued ? ' · ' + queued + ' waiting' : ''));
    } else {
      let latest = null;
      for (const s of Object.values(subj)) {
        if (s.locality !== 'local' || !isNum(s.ref.last_active)) continue;
        if (!latest || s.ref.last_active > latest.ref.last_active) latest = s;
      }
      sub = latest ? ago(latest.ref.last_active, '', 'Idle · last local activity ', ' ago · ' + latest.name) : t('div', '', 'Idle · no local requests in progress');
    }
    swap($('eng-sub'), [sub]);

    if (!lanes.length) {
      swap($('lanes'), [t('div', 'lane-empty', sched.available ? 'Nothing on the GPU.' : 'Lanes unavailable while the scheduler is down.')]);
    } else {
      swap($('lanes'), lanes.map(([id, x]) => {
        const s = subj[id];
        const lane = el('div', 'lane');
        const ph = livePhase(x);
        const st = ph === 'decode' ? { label: 'Decoding', tone: 'live', pulse: true }
          : ph === 'prefill' ? { label: 'Prefilling', tone: 'live', pulse: true }
          : ph === 'queued' ? { label: 'Waiting for GPU', tone: 'live' } : { label: 'Working', tone: 'live', pulse: true };
        const nums = [];
        if (ph === 'decode' && isNum(x.generated_tokens)) nums.push(fmtInt(x.generated_tokens) + ' tokens written');
        if (isNum(x.prompt_tokens)) nums.push(fmtCompact(x.prompt_tokens) + ' token prompt');
        if (ph === 'prefill' && isNum(x.prefill_tokens)) nums.push(fmtCompact(x.prefill_tokens) + ' prefilled');
        if (isNum(x.cache_tokens) && x.cache_tokens > 0) nums.push(fmtCompact(x.cache_tokens) + ' from cache');
        if (isNum(x.queued) && x.queued > 0 && ph !== 'queued') nums.push(x.queued + ' more queued');
        const who = s ? s.name + (s.kind === 'job' ? ' · job of ' + parentLabel(s.ref, names) : '') : shortId(id);
        lane.append(t('div', 'lane-name', who), stateEl(st), rateEl(id, 'lane-rate' + (ph === 'decode' ? '' : ' muted'), ''), t('div', 'lane-nums', nums.join(' · ') || 'Waiting for the first chunk'));
        return lane;
      }));
    }

    const busy = isNum(host.gpu_busy_percent) ? host.gpu_busy_percent : null;
    $('gpu-v').textContent = busy === null ? 'unavailable' : fmtPct(busy) + ' busy';
    $('gpu-bar').firstElementChild.style.width = (busy || 0) + '%';
    $('gpu-bar').className = 'bar' + (isNum(host.gpu_temp_c) && host.gpu_temp_c >= 90 ? ' warn' : '');
    const g = [];
    if (isNum(host.gpu_temp_c)) g.push(host.gpu_temp_c.toFixed(0) + '°C');
    if (isNum(host.gpu_power_w)) g.push(host.gpu_power_w.toFixed(0) + ' W' + (host.power_sensor_label === 'PPT' ? ' package' : ''));
    if (isNum(host.gpu_clock_mhz)) g.push(Math.round(host.gpu_clock_mhz) + ' MHz');
    $('gpu-sub').textContent = g.join(' · ');

    if (isNum(host.ram_used_bytes) && isNum(host.ram_total_bytes) && host.ram_total_bytes > 0) {
      const frac = host.ram_used_bytes / host.ram_total_bytes;
      $('mem-v').textContent = fmtBytes(host.ram_used_bytes) + ' of ' + fmtBytes(host.ram_total_bytes);
      $('mem-bar').firstElementChild.style.width = Math.min(100, frac * 100).toFixed(1) + '%';
      $('mem-bar').className = 'bar' + (frac > .95 ? ' fault' : frac > .85 ? ' warn' : '');
      $('mem-sub').textContent = fmtBytes(host.ram_available_bytes) + ' available to the OS';
    } else {
      $('mem-v').textContent = 'unavailable';
      $('mem-bar').firstElementChild.style.width = '0%';
      $('mem-sub').textContent = '';
    }
    const hr = $('headroom-v');
    hr.textContent = mem.available ? fmtBytes(mem.headroom_bytes) : 'unavailable';
    hr.className = 't' + (isNum(mem.headroom_bytes) && mem.headroom_bytes < 0 ? ' fault' : isNum(mem.headroom_bytes) && mem.headroom_bytes < 4 * 1024 ** 3 ? ' warn' : '');

    const models = (mem.models || []).map((m) => {
      const r = el('div', 'kv');
      r.append(el('span', '', 'Model'), t('b', '', (m.id || 'unknown') + ' · ' + fmtBytes(m.weights_bytes) +
        (m.weights_reclaimable === true ? ' reclaimable' : m.weights_reclaimable === false ? ' pinned' : '')));
      return r;
    });
    swap($('models'), models.length ? models : [t('div', 'kv muted', 'No resident model reported')]);

    $('sched-v').textContent = sched.available
      ? 'decode chunk ' + fmtInt(sched.chunk_tokens) + ' · prefill batch ' + fmtInt(sched.read_chunk_tokens) + ' · slice ' + (isNum(sched.slice_seconds) ? sched.slice_seconds + ' s' : 'unavailable')
      : 'unavailable';
    $('sched-edit').style.visibility = canControl && sched.available && sched.can_control === true ? 'visible' : 'hidden';
  }

  /* ---------- agents ---------- */
  function renderAgents(data) {
    const ids = (data.identities || []).slice().sort((a, b) => String(a.name || a.id).localeCompare(String(b.name || b.id)));
    const metrics = (data.metrics && data.metrics.instances) || {};
    const children = (data.children && data.children.items) || [];
    $('agents-count').textContent = ids.length ? String(ids.length) : '';
    const cols = [{ h: 'Agent' }, { h: 'State', w: '170px' }, { h: 'Model' }, { h: 'Typical speed', w: '160px', tip: SPEED_HELP },
      { h: 'Last request', w: '150px', tip: 'Token counts of the latest completed request' }, { h: 'Jobs', w: '112px' }];
    if (canControl) cols.push({ h: '', w: '304px', r: true });
    const rows = [];
    if (!ids.length) rows.push(wideRow(cols, 'No persistent agents registered.', 'empty'));
    for (const a of ids) {
      const st = stateOf(data, a, a.instance);
      const im = metrics[a.instance] || null;
      const nameBtn = t('button', 'agent-name', a.name || a.id, 'Show details');
      nameBtn.type = 'button';
      nameBtn.addEventListener('click', () => openDetails(a.id));
      const nameCell = cell(nameBtn, isNum(a.last_active) ? ago(a.last_active, 'l2', 'active ') : 'no recent activity');

      const wanted = a.desired_phase;
      const trivial = wanted === a.actual_phase || (wanted === 'active' && ['idle', 'running', 'queued'].includes(a.actual_phase));
      const stCell = stateCell(st, !trivial && wanted && wanted !== 'unknown' ? 'requested: ' + wanted : '');

      const speed = im && (isNum(im.prefill_tps_ewma) || isNum(im.generation_tps_ewma))
        ? cell('prefill ' + (isNum(im.prefill_tps_ewma) ? fmtRate(im.prefill_tps_ewma) : '—'), 'decode ' + (isNum(im.generation_tps_ewma) ? fmtRate(im.generation_tps_ewma) : '—'), SPEED_HELP)
        : cell(t('div', 'l1 muted', 'none yet'), 'no completed requests');

      const latest = im && im.tokens && im.tokens.latest;
      const last = latest && isNum(latest.prompt_tokens)
        ? cell(fmtCompact(latest.prompt_tokens) + ' in · ' + fmtCompact(latest.completion_tokens) + ' out',
            isNum(latest.cached_tokens) && latest.prompt_tokens > 0 ? Math.round(latest.cached_tokens / latest.prompt_tokens * 100) + '% cached' : '',
            'Latest completed request: ' + fmtInt(latest.prompt_tokens) + ' prompt tokens, ' + fmtInt(latest.completion_tokens) + ' generated, ' + fmtInt(latest.cached_tokens) + ' served from cache')
        : cell(t('div', 'l1 muted', '—'), '');

      const own = children.filter((c) => c.parent === a.id);
      const openJobs = own.filter((c) => !TERMINAL.includes(c.actual_phase)).length;
      let jobsTop;
      if (own.length) {
        jobsTop = t('button', 'link l1', openJobs ? plural(openJobs, 'open job') : 'none open');
        jobsTop.type = 'button';
        jobsTop.addEventListener('click', () => setWorkQuery(a.id));
      } else {
        jobsTop = t('div', 'l1 muted', 'none');
      }
      const cells = [nameCell, stCell, modelCell(a.backend, a.locality), speed, last, cell(jobsTop, own.length ? own.length.toLocaleString() + ' total' : '')];
      if (canControl) {
        const busy = inflightIds.has(a.id);
        const acts = el('div', 'actions');
        acts.append(btn('Console', 'sm primary', () => openViewer({ identity: a.id }), 'Open the native console in a terminal'));
        acts.append(btn('Message', 'sm', () => openMessageModal(a.id)));
        const paused = a.actual_phase === 'paused' || a.desired_phase === 'paused' || a.actual_phase === 'stopped';
        const toggle = paused
          ? btn(busy ? '…' : 'Resume', 'sm', () => sendAction(a.id, 'resume'))
          : btn(busy ? '…' : 'Pause', 'sm quiet', () => sendAction(a.id, 'pause'));
        toggle.disabled = busy;
        toggle.style.width = '64px';
        acts.append(toggle);
        const stopB = btn(busy ? '…' : 'Stop', 'sm quiet stop', () => {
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
    $('agent-title').textContent = a.name || a.id;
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
      kv('State', stateOf(lastData, a, a.instance).label + (a.desired_phase ? ' · requested ' + a.desired_phase : '')),
      kv('Model', a.backend || 'none'),
      kv('Runs on', a.locality || 'unknown'),
      kv('Station', (a.station || '—') + (grants.directory ? ' · ' + grants.directory : '')),
      kv('MCP servers', grants.mcp_servers && grants.mcp_servers.length ? grants.mcp_servers.join(', ') : 'none'),
      kv('Compaction', a.compaction ? 'on' : 'off'),
      kv('Requests', ['completed', 'failed', 'running', 'queued'].filter((k) => isNum(ic[k]) && (ic[k] > 0 || k === 'completed')).map((k) => fmtInt(ic[k]) + ' ' + k).join(' · ') || 'unavailable'),
      kv('Pending', plural((a.counts && a.counts.pending_deliveries) || 0, 'message') + ' · ' + plural((a.counts && a.counts.pending_controls) || 0, 'control')),
      kv('Runtime revision', isNum(a.runtime_revision) ? String(a.runtime_revision) : 'unavailable'),
      kv('Identity', copyId(a.id)),
      kv('Instance', copyId(a.instance)),
    ]);
  }

  /* ---------- jobs and sessions ---------- */
  function setWorkQuery(q) {
    workQuery = q;
    workSearch.value = q;
    workClear.style.visibility = q ? 'visible' : 'hidden';
    if (lastData) renderWork(lastData);
    $('work-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function jobCols() {
    const cols = [{ h: 'Job' }, { h: 'Started by', w: '150px' }, { h: 'State', w: '170px' }, { h: 'Model', w: '190px' },
      { h: 'Activity', w: '140px' }, { h: 'Typical decode', w: '118px', tip: SPEED_HELP }];
    if (canControl) cols.push({ h: '', w: '76px', r: true });
    return cols;
  }
  function jobRow(data, cols, c, names) {
    const metrics = (data.metrics && data.metrics.instances) || {};
    const st = stateOf(data, c, c.id);
    const sub = t('div', 'l2', c.title && c.name ? c.name + ' · ' : '');
    sub.append(copyId(c.id));
    const job = cell(t('div', 'l1' + (c.title || c.name ? '' : ' muted'), jobTitle(c)), sub);
    const activity = isNum(c.last_active)
      ? cell(ago(c.last_active, 'l1', 'active '), isNum(c.created_at) ? ago(c.created_at, 'l2', 'started ') : '')
      : cell(isNum(c.created_at) ? ago(c.created_at, 'l1', isSession(c) ? 'open ' : 'started ', isSession(c) ? '' : ' ago') : 'unknown', '');
    const im = metrics[c.id];
    const speed = im && isNum(im.generation_tps_ewma) ? cell(fmtRate(im.generation_tps_ewma), '', SPEED_HELP) : cell('', '');
    const cells = [job, cell(parentLabel(c, names), ''), stateCell(st), modelCell(c.backend, c.locality), activity, speed];
    if (canControl) {
      cells.push(isSession(c) || c.actual_phase === 'deleted' ? el('span') : btn('View', 'sm', () => openViewer({ job: c.id }), 'Open this job in a terminal'));
    }
    return row(cols, cells, st.tone === 'live' ? 'live' : '');
  }
  function groupRow(cols, label, note) {
    const d = t('div', '', label + ' ');
    d.append(el('span', 'muted', note));
    return wideRow(cols, d, 'group');
  }
  function renderWork(data) {
    const items = (data.children && data.children.items) || [];
    const names = nameIndex(data);
    const cols = jobCols();
    const newest = (a, b) => (b.created_at || 0) - (a.created_at || 0) || String(a.id).localeCompare(String(b.id));
    const rows = [];
    const q = workQuery.trim().toLowerCase();
    let foot;
    if (q) {
      const matches = items.filter((c) => [c.id, c.name, c.title, c.parent, names[c.parent], c.backend, c.station, c.actual_phase]
        .some((v) => typeof v === 'string' && v.toLowerCase().includes(q))).sort(newest);
      $('work-count').textContent = plural(matches.length, 'match', 'matches');
      if (!matches.length) rows.push(wideRow(cols, 'Nothing matches “' + workQuery + '”.', 'empty'));
      for (const c of matches.slice(0, 200)) rows.push(jobRow(data, cols, c, names));
      foot = matches.length > 200 ? 'Showing the newest 200 of ' + matches.length.toLocaleString() + ' matches. Narrow the search to see others.' : 'Newest first. Clear the search to return to open work.';
    } else {
      const jobs = items.filter((c) => !isSession(c) && (isWorking(data, c) || !TERMINAL.includes(c.actual_phase))).sort(newest);
      const sessions = items.filter((c) => isSession(c) && !isWorking(data, c)).sort(newest);
      const history = items.filter((c) => TERMINAL.includes(c.actual_phase) && !isWorking(data, c));
      const running = jobs.filter((c) => isWorking(data, c)).length;
      $('work-count').textContent = jobs.length + sessions.length ? (jobs.length + sessions.length) + ' open' : '';
      rows.push(groupRow(cols, 'Jobs', jobs.length ? running + ' running · ' + (jobs.length - running) + ' waiting with their context held · newest first' : 'none open'));
      for (const c of jobs) rows.push(jobRow(data, cols, c, names));
      rows.push(groupRow(cols, 'Interactive sessions', sessions.length ? sessions.length + ' · Codex and OpenCode windows registered with CointOS' : 'none open'));
      for (const c of sessions) rows.push(jobRow(data, cols, c, names));
      const byPhase = {};
      for (const c of history) byPhase[c.actual_phase] = (byPhase[c.actual_phase] || 0) + 1;
      foot = history.length ? 'Finished: ' + Object.entries(byPhase).sort((x, y) => y[1] - x[1]).map(([p, n]) => n.toLocaleString() + ' ' + p).join(' · ') + '. Search to find one.' : 'No finished jobs.';
    }
    swap($('work'), [grid(cols, rows)]);
    $('work-foot').textContent = foot;
  }

  /* ---------- lower row ---------- */
  function renderUpcoming(data) {
    const all = data.schedules || [];
    const pending = all.filter((s) => s.enabled && !s.finished).sort((a, b) => (isNum(a.next_due) ? a.next_due : Infinity) - (isNum(b.next_due) ? b.next_due : Infinity));
    const finished = all.filter((s) => s.finished).length;
    const disabled = all.filter((s) => !s.enabled && !s.finished).length;
    $('upcoming-count').textContent = pending.length ? pending.length + ' scheduled' : '';
    const rows = pending.map((s) => {
      const r = el('div', 'row');
      const id = (s.id || '').replace(/^schedule[.]/, '');
      const dot = id.indexOf('.');
      const main = el('div', 'row-main');
      main.append(t('div', 'l1', dot > 0 ? id.slice(dot + 1) : id, s.id || ''));
      main.append(t('div', 'l2', [dot > 0 ? id.slice(0, dot) : '', (s.cron || 'once') + (s.timezone ? ' ' + s.timezone : '')].filter(Boolean).join(' · ')));
      const end = t('div', 'row-end', isNum(s.next_due) ? '' : 'unscheduled', isNum(s.next_due) ? fmtStamp(s.next_due) : '');
      if (isNum(s.next_due)) end.dataset.due = String(s.next_due);
      r.append(main, end);
      return r;
    });
    swap($('upcoming'), rows.length ? rows : [t('div', 'empty-line', 'Nothing scheduled.')]);
    const notes = [];
    if (finished) notes.push(finished + ' finished one-off');
    if (disabled) notes.push(disabled + ' disabled');
    $('upcoming-foot').textContent = notes.length ? notes.join(' · ') + ' not shown' : '';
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
      const who = g.subject && subj[g.subject] ? subj[g.subject].name : g.subject ? (names[g.subject] || shortId(g.subject)) : '';
      const pub = g.publisher && !['runtime', 'system'].includes(g.publisher) ? (names[g.publisher] || g.publisher) : '';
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
    add('Health probe', isNum(health.last_probe_at) ? ago(health.last_probe_at, '', '') : t('b', '', 'none recent'), '');
    swap($('totals'), rows);
  }

  function renderAll(data) {
    $('ro-pill').hidden = canControl;
    $('global-controls').hidden = !canControl;
    renderSummary(data);
    renderAttention(data);
    renderEngine(data);
    renderAgents(data);
    renderWork(data);
    renderUpcoming(data);
    renderActivity(data);
    renderTotals(data);
    if (detailsId && $('dlg-agent').open) fillDetails();
    updateTimes(nowOf(data));
    rateEls = Array.from(document.querySelectorAll('[data-rate]'));
    drawLive();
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
        const opt = el('option', '', item.name || item.id);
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
      for (const b of groups[g]) { const o = el('option', '', backendParts(b)[0]); o.value = b; og.append(o); }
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
      showToast('Opened console for ' + (payload.identity || shortId(payload.job)));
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

  /* Dismissed alerts stay hidden until an alert of the same type happens after the newest one dismissed. */
  async function dismissAlerts(list) {
    if (!canControl || !list.length) return;
    const until = Math.max(...list.map((a) => a.last_at));
    const undo = () => { for (const a of list) dismissedNow.delete(a.type); if (lastData) renderAttention(lastData); };
    for (const a of list) dismissedNow.set(a.type, until);
    if (lastData) renderAttention(lastData);
    try {
      const res = await fetch('/dashboard/alerts/dismiss', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ types: list.map((a) => a.type), until: until })
      });
      if (!res.ok) { undo(); showToast('Dismiss failed (' + res.status + ')', true); return; }
      showToast(list.length === 1 ? 'Dismissed ' + humanType(list[0].type) : 'Dismissed ' + list.length + ' alerts');
      await refresh();
    } catch (err) {
      undo();
      showToast('Dismiss error: ' + err.message, true);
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

  async function refresh() {
    if (inFlight || pollPaused) return;
    inFlight = true;
    try {
      const res = await fetch('/dashboard/data', { cache: 'no-store' });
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
      navigator.clipboard.writeText(c.dataset.copy).then(() => showToast('Copied ' + shortId(c.dataset.copy))).catch(() => {});
    }
  });

  $('form-sched').addEventListener('submit', submitScheduler);
  $('sched-edit').addEventListener('click', openSchedModal);
  $('btn-dismiss-all').addEventListener('click', () => { if (lastData) dismissAlerts(visibleAlerts(lastData)); });

  liveBtn.addEventListener('click', () => {
    if (liveBtn.classList.contains('err')) { pollPaused = false; refresh(); return; }
    pollPaused = !pollPaused;
    if (pollPaused) setConn('warn', 'Paused · click to resume');
    else refresh();
  });

  workSearch.addEventListener('input', () => {
    workQuery = workSearch.value;
    workClear.style.visibility = workQuery ? 'visible' : 'hidden';
    if (lastData) renderWork(lastData);
  });
  workClear.addEventListener('click', () => setWorkQuery(''));

  const moreMenu = $('more-menu');
  document.addEventListener('click', (ev) => { if (moreMenu.open && !moreMenu.contains(ev.target)) moreMenu.open = false; });
  $('btn-msg-open').addEventListener('click', () => openMessageModal());
  $('btn-spawn-open').addEventListener('click', () => openSpawnModal());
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
      if (!res.ok) { showToast('Spawn failed (' + res.status + ')', true); return; }
      $('dlg-spawn').close(); showToast('Spawned a job for ' + identity); await refresh();
    } catch (err) { showToast('Spawn error: ' + err.message, true); }
  });

  /* Agent, job and host state is a snapshot sampled every few seconds while the tab is visible;
     decode throughput arrives separately, pushed by the scheduler as tokens are generated. */
  function startPoll() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, SAMPLE_SECONDS * 1000);
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { refresh(); kick(); }
  });
  setStreamState();
  openStream();
  refresh();
  startPoll();
})();
</script>
</body>
</html>
"""
