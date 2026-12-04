"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
import json
import math
import os
import time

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
_ALERT_MARKERS = ('fail', 'died', 'exhausted', 'unresponsive', 'wedged', 'stall', 'stuck', 'broken',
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
        if now - at <= _ALERT_WINDOW_SECONDS and any(marker in kind for marker in _ALERT_MARKERS):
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

    recent, last_probe, last_active, alerts = _event_views(tail, time.time())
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
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font:14px/1.45 var(--sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;}
button,input,select,textarea{font:inherit;color:inherit;}
.num{font-variant-numeric:tabular-nums;}
.muted{color:var(--ink-3);}
.sub{font-size:12.5px;color:var(--ink-3);margin-top:1px;}
.nowrap{white-space:nowrap;}

/* Buttons */
.btn{appearance:none;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;cursor:pointer;
  padding:5px 11px;border-radius:7px;border:1px solid var(--line-2);background:var(--panel);
  font-size:13px;font-weight:560;line-height:1.3;transition:background .12s,border-color .12s;}
.btn:hover:not(:disabled){background:var(--sunk);border-color:var(--ink-3);}
.btn:disabled{opacity:.45;cursor:not-allowed;}
.btn:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:2px solid var(--live);outline-offset:2px;}
.btn.primary{background:var(--ink);border-color:var(--ink);color:#fff;}
.btn.primary:hover:not(:disabled){background:#30343c;border-color:#30343c;}
.btn.quiet{background:transparent;border-color:transparent;color:var(--ink-2);}
.btn.quiet:hover:not(:disabled){background:rgba(0,0,0,.05);border-color:transparent;color:var(--ink);}
.btn.stop:hover:not(:disabled){color:var(--fault);background:var(--fault-bg);}
.btn.sm{padding:3px 9px;font-size:12.5px;border-radius:6px;}
.link{appearance:none;border:0;background:none;padding:0;cursor:pointer;color:var(--ink-2);
  text-decoration:underline;text-decoration-color:var(--line-2);text-underline-offset:3px;font-size:inherit;}
.link:hover{color:var(--ink);text-decoration-color:var(--ink-3);}

/* Header */
.top{position:sticky;top:0;z-index:20;background:rgba(244,244,241,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);}
.top-in{max-width:1240px;margin:0 auto;padding:9px 24px;display:flex;align-items:center;gap:14px;}
.brand{font-weight:760;letter-spacing:-.02em;font-size:15px;}
.summary{flex:1;min-width:0;color:var(--ink-2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.top-actions{display:flex;align-items:center;gap:6px;flex-shrink:0;}
.conn{display:inline-flex;align-items:center;gap:7px;padding:4px 10px;border-radius:999px;cursor:pointer;
  border:1px solid var(--line-2);background:var(--panel);font-size:12.5px;font-weight:600;color:var(--ink-2);}
.conn.ok{color:var(--live);border-color:var(--live-line);background:var(--live-bg);}
.conn.warn{color:var(--warn);border-color:var(--warn-line);background:var(--warn-bg);}
.conn.err{color:var(--fault);border-color:var(--fault-line);background:var(--fault-bg);}
.conn .ts{font:500 12px/1 var(--mono);opacity:.8;}
.ro{font-size:12.5px;color:var(--ink-3);}
.menu{position:relative;}
.menu summary{list-style:none;}
.menu summary::-webkit-details-marker{display:none;}
.menu-pop{position:absolute;right:0;top:calc(100% + 6px);z-index:30;min-width:200px;padding:5px;
  background:var(--panel);border:1px solid var(--line-2);border-radius:9px;box-shadow:0 10px 28px rgba(20,20,25,.12);
  display:flex;flex-direction:column;}
.menu-pop .btn{justify-content:flex-start;width:100%;}

/* Layout */
main{max-width:1240px;margin:0 auto;padding:18px 24px 56px;display:flex;flex-direction:column;gap:22px;}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);min-width:0;}
.sec-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;margin:0 2px 8px;flex-wrap:wrap;}
h2{margin:0;font-size:15px;font-weight:680;letter-spacing:-.01em;}
h2 .count{font-weight:500;color:var(--ink-3);margin-left:6px;}
.eyebrow{font-size:12.5px;color:var(--ink-3);}

/* Attention */
.attention{display:flex;flex-direction:column;gap:6px;}
.att{display:flex;align-items:baseline;gap:10px;padding:9px 14px;border-radius:9px;border:1px solid var(--line);background:var(--panel);}
.att .dot{transform:translateY(-1px);}
.att b{font-weight:640;}
.att .att-detail{color:var(--ink-2);}
.att .att-act{margin-left:auto;flex-shrink:0;}
.att.fault{background:var(--fault-bg);border-color:var(--fault-line);color:var(--fault);}
.att.warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn);}
.att.info{color:var(--ink-2);}
.att.fault b,.att.warn b,.att.info b{color:var(--ink);}
.att.clear{border:0;background:transparent;padding:0 2px;color:var(--ink-3);}

/* State marks */
.dot{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block;flex:none;}
.dot.hollow{background:transparent;box-shadow:inset 0 0 0 1.5px currentColor;}
.pulse{animation:pulse 1.6s ease-in-out infinite;}
@keyframes pulse{0%,100%{opacity:1;}50%{opacity:.3;}}
.state{display:inline-flex;align-items:center;gap:7px;font-weight:600;font-size:13px;white-space:nowrap;}
.state.live{color:var(--live);}
.state.warn{color:var(--warn);}
.state.fault{color:var(--fault);}
.state.idle{color:var(--ink-2);}
.state.done{color:var(--ink-3);font-weight:500;}

/* Local inference */
.engine{display:grid;grid-template-columns:minmax(0,1fr) 330px;}
.engine-main{padding:18px 22px 16px;min-width:0;display:flex;flex-direction:column;}
.engine-side{border-left:1px solid var(--line);background:var(--sunk);border-radius:0 var(--r) var(--r) 0;
  padding:16px 20px;display:flex;flex-direction:column;gap:13px;min-width:0;}
.engine-top{display:block;}
.engine-foot{display:flex;justify-content:space-between;align-items:baseline;gap:8px 18px;flex-wrap:wrap;
  margin-top:14px;padding-top:11px;border-top:1px solid var(--line);font-size:13px;}
.engine-foot b{font-weight:600;}
.engine-state{font-size:34px;font-weight:720;letter-spacing:-.035em;line-height:1.1;margin-top:3px;}
.engine-state.live{color:var(--live);}
.engine-state.off{color:var(--ink-3);}
.engine-state .unit{font-size:15px;font-weight:550;letter-spacing:0;color:var(--ink-3);margin-left:6px;}
.engine-sub{color:var(--ink-2);margin-top:3px;}
.spark-box{margin-top:12px;flex:1;display:flex;flex-direction:column;min-height:76px;}
.spark{width:100%;flex:1;min-height:52px;max-height:110px;display:block;overflow:visible;}
.spark-area{fill:var(--live-bg);}
.spark-line{fill:none;stroke:var(--live);stroke-width:1.6;stroke-linejoin:round;stroke-linecap:round;}
.spark-base{stroke:var(--line-2);stroke-width:1;}
.spark-cap{font-size:12px;color:var(--ink-3);margin-top:4px;display:flex;justify-content:space-between;}
.lanes{margin-top:14px;border-top:1px solid var(--line);}
.lane{display:grid;grid-template-columns:minmax(0,1.2fr) 150px minmax(0,1.6fr);gap:14px;align-items:baseline;
  padding:9px 0;border-bottom:1px solid var(--line);}
.lane:last-child{border-bottom:0;}
.lane-name{font-weight:620;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.lane-nums{color:var(--ink-2);font-size:13px;}
.gauge-top{display:flex;align-items:baseline;justify-content:space-between;gap:10px;}
.gauge-k{font-size:12.5px;color:var(--ink-3);}
.gauge-v{font-weight:650;}
.bar{height:6px;border-radius:3px;background:var(--line);margin-top:6px;overflow:hidden;}
.bar > i{display:block;height:100%;width:0;background:var(--ink-2);border-radius:3px;transition:width .3s;}
.bar.warn > i{background:var(--warn);}
.bar.fault > i{background:var(--fault);}
.gauge-sub{font-size:12.5px;color:var(--ink-3);margin-top:4px;}
.side-rule{border-top:1px solid var(--line);}
.kv{display:flex;align-items:baseline;justify-content:space-between;gap:12px;font-size:13px;}
.kv > span{color:var(--ink-3);flex-shrink:0;}
.kv > b{font-weight:600;text-align:right;min-width:0;overflow-wrap:anywhere;}
.kv > b.warn{color:var(--warn);}
.kv > b.fault{color:var(--fault);}
.sched-form{display:grid;grid-template-columns:repeat(3,minmax(0,150px));gap:8px;margin-top:10px;justify-content:end;}
.sched-form label{display:flex;flex-direction:column;gap:3px;font-size:12px;color:var(--ink-3);}
.sched-form input{width:100%;padding:5px 7px;border:1px solid var(--line-2);border-radius:6px;background:var(--panel);font-family:var(--mono);font-size:13px;}
.sched-form .row{grid-column:1/-1;display:flex;gap:6px;align-items:center;justify-content:flex-end;}
.sched-msg{font-size:12.5px;}
.sched-msg.err{color:var(--fault);}
.sched-msg.ok{color:var(--live);}

/* Tables */
.tbl-wrap{overflow-x:auto;}
table{width:100%;border-collapse:collapse;}
th{font-size:12px;font-weight:560;color:var(--ink-3);text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap;}
td{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top;}
tbody tr:last-child td{border-bottom:0;}
th.r,td.r{text-align:right;}
tr.is-live td:first-child{box-shadow:inset 3px 0 var(--live);}
.agent-name{appearance:none;border:0;background:none;padding:0;cursor:pointer;font-weight:660;font-size:14.5px;text-align:left;}
.agent-name:hover{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--line-2);}
.agent-name::after{content:" ▸";font-size:10px;color:var(--ink-3);}
.agent-name[aria-expanded="true"]::after{content:" ▾";}
.speed{display:grid;grid-template-columns:auto auto;gap:0 8px;justify-content:start;font-size:13px;}
.speed span{color:var(--ink-3);}
.actions{display:flex;gap:5px;justify-content:flex-end;}
table.agents td{white-space:nowrap;}
table.agents tr.details td{white-space:normal;}
.agent-name{white-space:nowrap;}
tr.details td{background:var(--sunk);font-size:12.5px;color:var(--ink-2);padding-top:9px;padding-bottom:11px;}
.det-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:5px 20px;}
.det-grid span{color:var(--ink-3);margin-right:6px;}
.copy-id{font:500 11.5px/1.3 var(--mono);color:var(--ink-3);cursor:pointer;border-radius:4px;padding:0 3px;margin-left:-3px;}
.copy-id:hover{background:var(--line);color:var(--ink);}
.empty{padding:16px 12px;color:var(--ink-3);}

/* Work */
.work-tools{display:flex;align-items:center;gap:6px;}
.search{width:250px;max-width:100%;padding:5px 10px;border:1px solid var(--line-2);border-radius:7px;background:var(--panel);font-size:13px;}
.group-h{display:flex;align-items:baseline;gap:8px;padding:16px 12px 4px;font-size:12.5px;font-weight:620;color:var(--ink-2);border-top:1px solid var(--line);}
.group-h .muted{font-weight:500;}
.group-h:first-child{padding-top:10px;}
.group-foot{padding:8px 12px 12px;font-size:12.5px;color:var(--ink-3);display:flex;gap:10px;align-items:baseline;flex-wrap:wrap;}
.history{border-top:1px solid var(--line);padding:11px 12px;font-size:12.5px;color:var(--ink-3);}
tr.group td{padding:14px 12px 6px;font-size:12.5px;font-weight:620;color:var(--ink-2);border-bottom:1px solid var(--line);background:var(--sunk);}
tr.group td .muted{font-weight:500;}
tr.more td{padding:6px 12px;font-size:12.5px;}
.sessions{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:0 18px;padding:0 12px 10px;}
.session{padding:7px 0;border-bottom:1px solid var(--line);min-width:0;}
.session .sub{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
table.jobs td:nth-child(2),table.jobs td:nth-child(3),table.jobs td:nth-child(5),table.jobs td:nth-child(6){white-space:nowrap;}

/* Lower row */
.lower{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr) minmax(0,.9fr);gap:16px;align-items:start;}
.lower .panel{padding:14px 16px;}
.list{display:flex;flex-direction:column;}
.row{display:flex;align-items:baseline;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px solid var(--line);font-size:13px;}
.row:last-child{border-bottom:0;}
.row-main{min-width:0;}
.row-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.row-end{flex-shrink:0;text-align:right;white-space:nowrap;}
.row-end.warn{color:var(--warn);font-weight:600;}
.ev{display:flex;align-items:baseline;gap:8px;min-width:0;}
.ev .dot{transform:translateY(-1px);color:var(--line-2);}
.ev.warn .dot{color:var(--warn);}
.ev.fault .dot{color:var(--fault);}
.ev.fault .row-title{color:var(--fault);}
.times{color:var(--ink-3);font-size:12.5px;}
.totals{display:flex;flex-direction:column;gap:11px;}
.totals .gauge-sub{text-align:right;}
.total-v{font-weight:650;}
.foot-note{font-size:12.5px;color:var(--ink-3);margin-top:8px;}

/* Dialogs and toast */
dialog{border:1px solid var(--line-2);border-radius:12px;padding:0;width:min(500px,calc(100vw - 28px));
  background:var(--panel);color:var(--ink);box-shadow:0 24px 60px rgba(20,20,25,.22);}
dialog::backdrop{background:rgba(20,20,25,.38);}
.dlg-head{padding:13px 18px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;}
.dlg-head h3{margin:0;font-size:15px;font-weight:680;}
.dlg-body{padding:16px 18px;display:flex;flex-direction:column;gap:12px;}
.field{display:flex;flex-direction:column;gap:5px;}
.field label{font-size:12.5px;color:var(--ink-2);font-weight:560;}
.field select,.field textarea{border:1px solid var(--line-2);border-radius:7px;padding:7px 9px;background:var(--panel);font-size:13.5px;}
.field textarea{min-height:110px;resize:vertical;}
.dlg-foot{padding:11px 18px;border-top:1px solid var(--line);background:var(--sunk);display:flex;justify-content:flex-end;gap:8px;border-radius:0 0 12px 12px;}
.toast{position:fixed;right:20px;bottom:20px;z-index:60;background:var(--ink);color:#fff;border-radius:8px;
  padding:9px 14px;font-size:13px;font-weight:550;max-width:400px;opacity:0;transform:translateY(6px);
  pointer-events:none;transition:opacity .16s,transform .16s;box-shadow:0 8px 24px rgba(20,20,25,.18);}
.toast.show{opacity:1;transform:none;}
.toast.err{background:var(--fault);}

@media (max-width:1020px){
  .engine{grid-template-columns:1fr;}
  .engine-side{border-left:0;border-top:1px solid var(--line);border-radius:0 0 var(--r) var(--r);}
  .lower{grid-template-columns:1fr;}
}
@media (max-width:680px){
  .top-in,main{padding-left:14px;padding-right:14px;}
  .summary{display:none;}
  .engine-top{flex-direction:column;align-items:flex-start;}
  .spark{width:100%;}
  .lane{grid-template-columns:1fr;gap:2px;}
}
</style>
</head>
<body>
<header class="top">
  <div class="top-in">
    <span class="brand">CointOS</span>
    <span id="summary" class="summary"></span>
    <div class="top-actions">
      <button id="retry-btn" type="button" class="btn sm" hidden>Retry</button>
      <button id="live-btn" type="button" class="conn warn" title="Pause or resume updates">
        <span id="conn-dot" class="dot pulse"></span><span id="conn-status">Connecting…</span><span id="updated-at" class="ts"></span>
      </button>
      <span id="ro-pill" class="ro" hidden>Read-only</span>
      <span id="global-controls" class="top-actions" hidden>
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
  <section id="attention" class="attention" aria-live="polite"></section>

  <section class="panel engine" aria-labelledby="engine-title">
    <div class="engine-main">
      <div id="engine-title" class="eyebrow">Local inference</div>
      <div class="engine-top">
        <div id="engine-state" class="engine-state">—</div>
        <div id="engine-sub" class="engine-sub"></div>
      </div>
      <div class="spark-box">
        <svg class="spark" viewBox="0 0 600 64" preserveAspectRatio="none" aria-hidden="true">
          <line class="spark-base" x1="0" y1="63.5" x2="600" y2="63.5" vector-effect="non-scaling-stroke"></line>
          <path id="spark-area" class="spark-area" d=""></path>
          <path id="spark-line" class="spark-line" d="" vector-effect="non-scaling-stroke"></path>
        </svg>
        <div class="spark-cap"><span id="spark-cap"></span><span>now</span></div>
      </div>
      <div id="lanes" class="lanes" hidden></div>
      <div class="engine-foot">
        <div id="models"></div>
        <div><span class="muted">Scheduler</span> <b id="sched-v" class="num">unavailable</b> <button id="sched-edit" type="button" class="link" hidden>Adjust</button></div>
      </div>
      <form id="sched-form" class="sched-form" hidden>
        <label>Decode chunk<input id="in-chunk" type="number" min="1" step="1" required></label>
        <label>Prefill batch<input id="in-read" type="number" min="1" step="1" required></label>
        <label>Slice (s)<input id="in-slice" type="number" min="0.01" step="any" required></label>
        <div class="row">
          <span id="sched-msg" class="sched-msg"></span>
          <button id="sched-cancel" type="button" class="btn sm quiet">Cancel</button>
          <button id="sched-submit" type="submit" class="btn sm primary">Apply</button>
        </div>
      </form>
    </div>
    <div class="engine-side">
      <div>
        <div class="gauge-top"><span class="gauge-k">GPU</span><span id="gpu-v" class="gauge-v num">unavailable</span></div>
        <div id="gpu-bar" class="bar"><i></i></div>
        <div id="gpu-sub" class="gauge-sub"></div>
      </div>
      <div>
        <div class="gauge-top"><span class="gauge-k">Memory in use</span><span id="mem-v" class="gauge-v num">unavailable</span></div>
        <div id="mem-bar" class="bar"><i></i></div>
        <div id="mem-sub" class="gauge-sub"></div>
      </div>
      <div class="kv" title="Runtime admission headroom for new GPU work. Not the same as free OS memory."><span>GPU admission headroom</span><b id="headroom-v" class="num">unavailable</b></div>
    </div>
  </section>

  <section id="agents" aria-labelledby="agents-title">
    <div class="sec-head"><h2 id="agents-title">Agents<span id="agents-count" class="count"></span></h2></div>
    <div class="panel tbl-wrap" id="agents-body"></div>
  </section>

  <section id="work-section" aria-labelledby="work-title">
    <div class="sec-head">
      <h2 id="work-title">Jobs and sessions<span id="work-count" class="count"></span></h2>
      <div class="work-tools">
        <input id="work-search" class="search" type="search" placeholder="Search all jobs, including finished" aria-label="Search jobs and sessions">
        <button id="work-clear" type="button" class="btn sm quiet" hidden>Clear</button>
      </div>
    </div>
    <div class="panel" id="work"></div>
  </section>

  <div class="lower">
    <section class="panel" aria-labelledby="upcoming-title">
      <div class="sec-head"><h2 id="upcoming-title">Upcoming</h2><span id="upcoming-count" class="eyebrow"></span></div>
      <div id="upcoming"></div>
    </section>
    <section class="panel" aria-labelledby="activity-title">
      <div class="sec-head"><h2 id="activity-title">Activity</h2><span class="eyebrow">health probes hidden</span></div>
      <div id="activity"></div>
    </section>
    <section class="panel" aria-labelledby="totals-title">
      <div class="sec-head"><h2 id="totals-title">Runtime totals</h2></div>
      <div id="totals" class="totals"></div>
    </section>
  </div>
</main>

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
  let schedDirty = false;
  let schedBusy = false;
  let schedOpen = false;
  let workQuery = '';
  let waitingAll = false;
  let sessionsAll = false;
  let toastTimer = null;
  let lastSampleAt = null;
  const openDetails = new Set();
  const inflightIds = new Set();
  const tpsHist = [];
  const MAX_HIST = 120;
  const SAMPLE_SECONDS = 3;
  const ALERT_MARKERS = ['fail', 'died', 'exhausted', 'unresponsive', 'wedged', 'stall', 'stuck', 'broken',
    'storm', 'pressure', 'memory.high', 'refusal', 'expired', 'hanging', 'push_lag', 'error'];
  const FAULT_MARKERS = ['fail', 'died', 'wedged', 'broken', 'exhausted', 'error'];
  const TERMINAL = ['complete', 'stopped', 'deleted', 'failed', 'cancelled'];
  const SPEED_HELP = 'Typical speed: weighted average over completed requests, with 25% weight on each new sample. ' +
    'Prefill counts new prompt tokens per second; decode counts generated tokens per second.';

  const $ = (id) => document.getElementById(id);
  const liveBtn = $('live-btn');
  const connDot = $('conn-dot');
  const connStatus = $('conn-status');
  const updatedAt = $('updated-at');
  const retryBtn = $('retry-btn');
  const roPill = $('ro-pill');
  const globalControls = $('global-controls');
  const schedForm = $('sched-form');
  const schedEdit = $('sched-edit');
  const inChunk = $('in-chunk');
  const inRead = $('in-read');
  const inSlice = $('in-slice');
  const schedSubmit = $('sched-submit');
  const schedMsg = $('sched-msg');
  const workSearch = $('work-search');
  const workClear = $('work-clear');
  const dlgMsg = $('dlg-message');
  const dlgSpawn = $('dlg-spawn');
  const toastEl = $('toast');

  /* ---------- helpers ---------- */
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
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
  function fmtAgo(ts, now) { return isNum(ts) ? fmtDur(now - ts) + ' ago' : 'unknown'; }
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
  function copyId(id) {
    const s = el('span', 'copy-id', shortId(id));
    s.title = id + ' · click to copy';
    s.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(id).then(() => showToast('Copied ' + shortId(id))).catch(() => {});
      }
    });
    return s;
  }
  function btn(label, cls, onClick, title) {
    const b = el('button', 'btn ' + (cls || ''), label);
    b.type = 'button';
    if (title) b.title = title;
    if (onClick) b.addEventListener('click', onClick);
    return b;
  }
  function stack(main, sub) {
    const d = el('div');
    if (main instanceof Node) d.append(main); else d.append(el('div', '', main));
    if (sub) d.append(sub instanceof Node ? sub : el('div', 'sub', sub));
    return d;
  }
  function table(headers, rows, opts) {
    const t = el('table');
    const thead = el('thead'), trh = el('tr');
    headers.forEach((h, i) => {
      const th = el('th', (opts && opts.right && opts.right.includes(i)) ? 'r' : '', h);
      if (opts && opts.titles && opts.titles[i]) th.title = opts.titles[i];
      trh.append(th);
    });
    thead.append(trh);
    const tbody = el('tbody');
    for (const r of rows) tbody.append(r instanceof Node ? r : rowOf(r, opts));
    t.append(thead, tbody);
    return t;
  }
  function rowOf(cells, opts) {
    const tr = el('tr');
    cells.forEach((c, i) => {
      const td = el('td', (opts && opts.right && opts.right.includes(i)) ? 'r' : '');
      if (c instanceof Node) td.append(c); else td.textContent = c === undefined || c === null ? '' : String(c);
      tr.append(td);
    });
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
    if (model === 'default' && provider) return stack(el('div', 'nowrap', provider), 'default model');
    return stack(el('div', 'nowrap', model), provider || (locality === 'local' ? 'this machine' : ''));
  }

  /* ---------- derived state ---------- */
  function liveOf(data, inst) {
    const t = ((data.telemetry || {}).instances || {})[inst];
    return t && t.active ? t : null;
  }
  function livePhase(t) {
    if (!t) return null;
    if (isNum(t.reading) && t.reading > 0) return 'prefill';
    if (isNum(t.generated_tokens) && t.generated_tokens > 0) return 'decode';
    if (isNum(t.running) && t.running > 0) return 'prefill';
    if (isNum(t.queued) && t.queued > 0) return 'queued';
    return 'active';
  }
  function stateOf(data, s, inst) {
    const t = liveOf(data, inst);
    const lp = livePhase(t);
    const p = s.actual_phase || 'unknown';
    if (s.exhausted) return { label: 'Exhausted', tone: 'fault' };
    if (lp === 'decode') return { label: 'Decoding', tone: 'live', pulse: true, detail: isNum(t.active_decode_tps) ? fmtRate(t.active_decode_tps) + ' now' : '' };
    if (lp === 'prefill') return { label: 'Prefilling', tone: 'live', pulse: true, detail: isNum(t.prompt_tokens) ? fmtCompact(t.prompt_tokens) + ' token prompt' : '' };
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
    const s = el('span', 'state ' + st.tone);
    s.append(el('span', 'dot' + (st.pulse ? ' pulse' : '') + (st.hollow ? ' hollow' : '')), document.createTextNode(st.label));
    return s;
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

  /* ---------- connection ---------- */
  function setConn(state, text) {
    liveBtn.className = 'conn ' + state;
    connDot.className = 'dot' + (state === 'ok' && !pollPaused ? ' pulse' : '');
    connStatus.textContent = text;
    retryBtn.hidden = state !== 'err';
  }

  /* ---------- attention ---------- */
  function attentionItems(data) {
    const items = [];
    const now = nowOf(data);
    const t = data.telemetry || {};
    const sched = t.scheduler || {};
    const mem = t.memory || {};
    const host = t.host || {};
    const counts = data.counts || {};
    const runtimeUp = Boolean(sched.available);
    if (!runtimeUp) {
      items.push({ tone: 'fault', title: 'Scheduler runtime is not responding.', detail: 'Agent states, speeds and GPU telemetry are unknown until it answers.' });
    }
    for (const a of data.identities || []) {
      const name = a.name || a.id;
      const p = a.actual_phase;
      if (a.exhausted) {
        items.push({ tone: 'fault', title: name + ' is exhausted.', detail: 'Its runtime instance reports exhaustion.', act: canControl ? ['Open console', () => openViewer({ identity: a.id })] : null });
      } else if (a.desired_phase === 'active' && (p === 'stopped' || p === 'failed' || p === 'deleted')) {
        items.push({ tone: 'fault', title: name + ' is ' + p + '.', detail: 'It is meant to be running.', act: canControl ? ['Resume', () => sendAction(a.id, 'resume')] : null });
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
        act: ['Show', () => setWorkQuery('failed')] });
    }
    const health = data.health || {};
    const alerts = health.alerts || [];
    if (alerts.length) {
      const fault = alerts.some((a) => markerTone(a.type) === 'fault');
      items.push({ tone: fault ? 'fault' : 'warn', title: 'Health alerts in the last hour:',
        detail: alerts.map((a) => humanType(a.type) + ' ×' + a.count + ' (latest ' + fmtAgo(a.last_at, now) + ')').join(' · ') });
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
    const target = $('attention');
    const items = attentionItems(data);
    target.replaceChildren();
    if (!items.length) {
      const ok = el('div', 'att clear');
      ok.append(el('span', '', 'Nothing needs attention.'));
      target.append(ok);
      return;
    }
    for (const it of items) {
      const row = el('div', 'att ' + it.tone);
      row.append(el('span', 'dot'), el('b', '', it.title));
      if (it.detail) row.append(el('span', 'att-detail', it.detail));
      if (it.act) {
        const b = btn(it.act[0], 'sm att-act', it.act[1]);
        row.append(b);
      }
      target.append(row);
    }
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
  function updateSpark() {
    const line = $('spark-line'), area = $('spark-area');
    if (!tpsHist.length) { line.setAttribute('d', ''); area.setAttribute('d', ''); return; }
    const w = 600, h = 64, top = 4;
    const series = tpsHist.length === 1 ? [tpsHist[0], tpsHist[0]] : tpsHist;
    const hi = Math.max(10, ...series) * 1.1;
    const step = w / (MAX_HIST - 1);
    const x0 = w - (series.length - 1) * step;
    const pts = series.map((v, i) => [(x0 + i * step).toFixed(1), (h - (Math.max(0, v) / hi) * (h - top)).toFixed(1)]);
    const d = 'M' + pts.map((p) => p[0] + ',' + p[1]).join(' L');
    line.setAttribute('d', d);
    area.setAttribute('d', d + ' L' + w + ',' + h + ' L' + pts[0][0] + ',' + h + ' Z');
    const peak = Math.max(...tpsHist);
    const span = fmtDur(tpsHist.length * SAMPLE_SECONDS);
    $('spark-cap').textContent = 'Decode, last ' + span + (peak > 0 ? ' · peak ' + fmtRate(peak) : ' · no decoding');
  }

  function renderEngine(data) {
    const t = data.telemetry || {};
    const host = t.host || {};
    const mem = t.memory || {};
    const sched = t.scheduler || {};
    const lg = t.local_generation || {};
    const now = nowOf(data);
    const subj = subjects(data);
    const lanes = Object.entries(t.instances || {})
      .filter(([id, x]) => x && x.active && !(subj[id] && subj[id].locality === 'hosted'));

    if (lastSampleAt !== data.generated_at) {
      lastSampleAt = data.generated_at;
      tpsHist.push(isNum(lg.tps) ? lg.tps : 0);
      if (tpsHist.length > MAX_HIST) tpsHist.shift();
    }
    updateSpark();

    const state = $('engine-state');
    state.replaceChildren();
    const phases = lanes.map(([, x]) => livePhase(x));
    if (isNum(lg.tps)) {
      state.className = 'engine-state live num';
      state.append(document.createTextNode(lg.tps.toFixed(1)), el('span', 'unit', 'tok/s decode'));
    } else if (phases.includes('prefill')) {
      state.className = 'engine-state live';
      state.textContent = 'Prefilling';
    } else if (lanes.length) {
      state.className = 'engine-state live';
      state.textContent = phases.every((p) => p === 'queued') ? 'Queued' : 'Working';
    } else if (!sched.available) {
      state.className = 'engine-state off';
      state.textContent = 'unavailable';
    } else {
      state.className = 'engine-state';
      state.textContent = 'Idle';
    }

    const sub = $('engine-sub');
    if (lanes.length) {
      const queued = phases.filter((p) => p === 'queued').length;
      sub.textContent = plural(lanes.length - queued, 'request') + ' on the GPU' + (queued ? ' · ' + queued + ' waiting' : '');
    } else {
      let latest = null;
      for (const s of Object.values(subj)) {
        if (s.locality !== 'local' || !isNum(s.ref.last_active)) continue;
        if (!latest || s.ref.last_active > latest.ref.last_active) latest = s;
      }
      sub.textContent = latest ? 'Last local activity ' + fmtAgo(latest.ref.last_active, now) + ' · ' + latest.name : 'No local requests in progress';
    }

    const lanesEl = $('lanes');
    lanesEl.replaceChildren();
    lanesEl.hidden = !lanes.length;
    for (const [id, x] of lanes) {
      const s = subj[id];
      const lane = el('div', 'lane');
      const who = el('div');
      who.append(el('div', 'lane-name', s ? s.name : shortId(id)));
      who.append(el('div', 'sub', s ? (s.kind === 'agent' ? 'agent' : 'job of ' + parentLabel(s.ref, nameIndex(data))) : 'unregistered instance'));
      const ph = livePhase(x);
      const st = ph === 'decode' ? { label: 'Decoding', tone: 'live', pulse: true }
        : ph === 'prefill' ? { label: 'Prefilling', tone: 'live', pulse: true }
        : ph === 'queued' ? { label: 'Waiting for GPU', tone: 'live' } : { label: 'Working', tone: 'live', pulse: true };
      const nums = [];
      if (ph === 'decode') {
        if (isNum(x.active_decode_tps)) nums.push(fmtRate(x.active_decode_tps));
        if (isNum(x.generated_tokens)) nums.push(fmtInt(x.generated_tokens) + ' tokens written');
      }
      if (isNum(x.prompt_tokens)) nums.push(fmtCompact(x.prompt_tokens) + ' token prompt');
      if (ph === 'prefill' && isNum(x.prefill_tokens)) nums.push(fmtCompact(x.prefill_tokens) + ' prefilled');
      if (isNum(x.cache_tokens) && x.cache_tokens > 0) nums.push(fmtCompact(x.cache_tokens) + ' from cache');
      if (isNum(x.queued) && x.queued > 0 && ph !== 'queued') nums.push(x.queued + ' more queued');
      lane.append(who, stateEl(st), el('div', 'lane-nums num', nums.join(' · ') || 'Waiting for the first chunk'));
      lanesEl.append(lane);
    }

    // GPU
    const busy = isNum(host.gpu_busy_percent) ? host.gpu_busy_percent : null;
    $('gpu-v').textContent = busy === null ? 'unavailable' : fmtPct(busy) + ' busy';
    $('gpu-bar').firstElementChild.style.width = (busy || 0) + '%';
    $('gpu-bar').className = 'bar' + (isNum(host.gpu_temp_c) && host.gpu_temp_c >= 90 ? ' warn' : '');
    const g = [];
    if (isNum(host.gpu_temp_c)) g.push(host.gpu_temp_c.toFixed(0) + '°C');
    if (isNum(host.gpu_power_w)) g.push(host.gpu_power_w.toFixed(0) + ' W' + (host.power_sensor_label === 'PPT' ? ' package' : ''));
    if (isNum(host.gpu_clock_mhz)) g.push(Math.round(host.gpu_clock_mhz) + ' MHz');
    $('gpu-sub').textContent = g.join(' · ');

    // Memory (OS view; model weights are not added to it)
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
    hr.className = 'num' + (isNum(mem.headroom_bytes) && mem.headroom_bytes < 0 ? ' fault' : isNum(mem.headroom_bytes) && mem.headroom_bytes < 4 * 1024 ** 3 ? ' warn' : '');

    // Models
    const models = $('models');
    models.replaceChildren();
    for (const m of mem.models || []) {
      const row = el('div');
      row.append(el('span', 'muted', 'Model '), el('b', '', m.id || 'unknown'),
        el('span', 'muted', ' · ' + fmtBytes(m.weights_bytes) + ' weights' + (m.weights_reclaimable === true ? ', reclaimable' : m.weights_reclaimable === false ? ', pinned' : '')));
      models.append(row);
    }

    // Scheduler
    $('sched-v').textContent = sched.available
      ? 'chunk ' + fmtInt(sched.chunk_tokens) + ' · prefill ' + fmtInt(sched.read_chunk_tokens) + ' · slice ' + (isNum(sched.slice_seconds) ? sched.slice_seconds + ' s' : 'unavailable')
      : 'unavailable';
    const canEdit = canControl && Boolean(sched.available && sched.can_control === true);
    schedEdit.hidden = !canEdit || schedOpen;
    schedForm.hidden = !canEdit || !schedOpen;
    if (canEdit && !schedDirty && !schedBusy && ![inChunk, inRead, inSlice].includes(document.activeElement)) {
      if (isNum(sched.chunk_tokens)) inChunk.value = String(sched.chunk_tokens);
      if (isNum(sched.read_chunk_tokens)) inRead.value = String(sched.read_chunk_tokens);
      if (isNum(sched.slice_seconds)) inSlice.value = String(sched.slice_seconds);
    }
  }

  /* ---------- agents ---------- */
  function renderAgents(data) {
    const body = $('agents-body');
    const ids = data.identities || [];
    const metrics = (data.metrics && data.metrics.instances) || {};
    const now = nowOf(data);
    const children = (data.children && data.children.items) || [];
    $('agents-count').textContent = ids.length ? String(ids.length) : '';
    body.replaceChildren();
    if (!ids.length) { body.append(el('div', 'empty', 'No persistent agents registered.')); return; }

    const headers = ['Agent', 'State', 'Model', 'Typical speed', 'Last request', 'Jobs'];
    if (canControl) headers.push('');
    const rows = [];
    for (const a of ids) {
      const st = stateOf(data, a, a.instance);
      const im = metrics[a.instance] || null;
      const tr = el('tr', st.tone === 'live' ? 'is-live' : '');

      const nameBtn = el('button', 'agent-name', a.name || a.id);
      nameBtn.type = 'button';
      nameBtn.setAttribute('aria-expanded', openDetails.has(a.id) ? 'true' : 'false');
      nameBtn.addEventListener('click', () => {
        if (openDetails.has(a.id)) openDetails.delete(a.id); else openDetails.add(a.id);
        if (lastData) renderAgents(lastData);
      });
      const nameCell = stack(nameBtn, isNum(a.last_active) ? 'active ' + fmtAgo(a.last_active, now) : 'no recent activity');

      const stateCell = el('div');
      stateCell.append(stateEl(st));
      const wanted = a.desired_phase;
      const trivial = wanted === a.actual_phase || (wanted === 'active' && ['idle', 'running', 'queued'].includes(a.actual_phase));
      if (st.detail) stateCell.append(el('div', 'sub num', st.detail));
      else if (!trivial && wanted && wanted !== 'unknown') stateCell.append(el('div', 'sub', 'requested: ' + wanted));

      let speed;
      if (im && (isNum(im.prefill_tps_ewma) || isNum(im.generation_tps_ewma))) {
        speed = el('div', 'speed num');
        speed.title = SPEED_HELP;
        speed.append(el('span', '', 'prefill'), el('b', '', isNum(im.prefill_tps_ewma) ? fmtRate(im.prefill_tps_ewma) : '—'));
        speed.append(el('span', '', 'decode'), el('b', '', isNum(im.generation_tps_ewma) ? fmtRate(im.generation_tps_ewma) : '—'));
      } else {
        speed = el('span', 'muted', 'no completed requests');
      }

      const latest = im && im.tokens && im.tokens.latest;
      let last;
      if (latest && isNum(latest.prompt_tokens)) {
        const cached = isNum(latest.cached_tokens) && latest.prompt_tokens > 0 ? Math.round(latest.cached_tokens / latest.prompt_tokens * 100) + '% of prompt cached' : '';
        last = stack(el('div', 'num nowrap', fmtCompact(latest.prompt_tokens) + ' in · ' + fmtCompact(latest.completion_tokens) + ' out'), cached);
        last.title = 'Latest completed request: ' + fmtInt(latest.prompt_tokens) + ' prompt tokens, ' + fmtInt(latest.completion_tokens) + ' generated, ' + fmtInt(latest.cached_tokens) + ' served from cache';
      } else {
        last = el('span', 'muted', '—');
      }

      const own = children.filter((c) => c.parent === a.id);
      const openJobs = own.filter((c) => !TERMINAL.includes(c.actual_phase)).length;
      const jobsCell = stack(own.length ? el('button', 'link', openJobs ? plural(openJobs, 'open job') : 'none open') : el('span', 'muted', 'none'),
        own.length ? own.length.toLocaleString() + ' total' : '');
      const jobLink = jobsCell.querySelector('button');
      if (jobLink) jobLink.addEventListener('click', () => setWorkQuery(a.id));

      const cells = [nameCell, stateCell, modelCell(a.backend, a.locality), speed, last, jobsCell];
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
        acts.append(toggle);
        const stopB = btn(busy ? '…' : 'Stop', 'sm quiet stop', () => {
          if (confirm('Stop ' + (a.name || a.id) + '? It will not wake for new events until resumed.')) sendAction(a.id, 'stop');
        });
        stopB.disabled = busy || a.actual_phase === 'stopped';
        acts.append(stopB);
        cells.push(acts);
      }
      cells.forEach((c) => { const td = el('td'); td.append(c); tr.append(td); });
      rows.push(tr);

      if (openDetails.has(a.id)) {
        const dt = el('tr', 'details');
        const td = el('td');
        td.colSpan = headers.length;
        const g = el('div', 'det-grid');
        const grants = a.station_grants || {};
        const kv = (k, v) => { const d = el('div'); d.append(el('span', '', k), v instanceof Node ? v : document.createTextNode(v)); g.append(d); };
        kv('Station', (a.station || '—') + (grants.directory ? ' · ' + grants.directory : ''));
        kv('MCP servers', grants.mcp_servers && grants.mcp_servers.length ? grants.mcp_servers.join(', ') : 'none');
        kv('Compaction', a.compaction ? 'on' : 'off');
        kv('Runs on', a.locality || 'unknown');
        const ic = a.input_counts || {};
        kv('Requests', ['completed', 'failed', 'running', 'queued'].filter((k) => isNum(ic[k]) && (ic[k] > 0 || k === 'completed')).map((k) => fmtInt(ic[k]) + ' ' + k).join(' · ') || 'unavailable');
        kv('Runtime revision', isNum(a.runtime_revision) ? String(a.runtime_revision) : 'unavailable');
        kv('Instance', copyId(a.instance));
        kv('Pending', plural((a.counts && a.counts.pending_deliveries) || 0, 'message') + ' · ' + plural((a.counts && a.counts.pending_controls) || 0, 'control'));
        td.append(g);
        dt.append(td);
        rows.push(dt);
      }
    }
    const t = table(headers, rows, { titles: { 3: SPEED_HELP, 4: 'Token counts of the latest completed request' } });
    t.className = 'agents';
    body.append(t);
  }

  /* ---------- jobs and sessions ---------- */
  function setWorkQuery(q) {
    workQuery = q;
    workSearch.value = q;
    workClear.hidden = !q;
    if (lastData) renderWork(lastData);
    $('work-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function phaseRank(p) {
    return { running: 0, queued: 1, interrupted: 2, creating: 3, idle: 4, paused: 5, active: 6, failed: 7, complete: 8, stopped: 9, deleted: 10 }[p] ?? 11;
  }
  function activityCell(c, now) {
    if (isNum(c.last_active)) return stack(el('div', 'nowrap', 'active ' + fmtAgo(c.last_active, now)), isNum(c.created_at) ? 'started ' + fmtAgo(c.created_at, now) : '');
    return stack(el('div', 'nowrap', isNum(c.created_at) ? 'started ' + fmtAgo(c.created_at, now) : 'unknown'), '');
  }
  function jobRows(data, list, names, withView) {
    const now = nowOf(data);
    const metrics = (data.metrics && data.metrics.instances) || {};
    return list.map((c) => {
      const st = stateOf(data, c, c.id);
      const titleEl = el('div', '', jobTitle(c));
      const subEl = el('div', 'sub');
      if (c.title && c.name) subEl.append(document.createTextNode(c.name + ' · '));
      subEl.append(copyId(c.id));
      const job = el('div');
      if (!c.title && !c.name) titleEl.className = 'muted';
      job.append(titleEl, subEl);
      const stateCell = el('div');
      stateCell.append(stateEl(st));
      if (st.detail) stateCell.append(el('div', 'sub num', st.detail));
      const im = metrics[c.id];
      const speed = im && isNum(im.generation_tps_ewma) ? el('span', 'num nowrap', fmtRate(im.generation_tps_ewma)) : el('span', 'muted', '');
      if (im && isNum(im.generation_tps_ewma)) speed.title = SPEED_HELP;
      const cells = [job, el('span', '', parentLabel(c, names)), stateCell, modelCell(c.backend, c.locality), activityCell(c, now), speed];
      if (withView) {
        cells.push(isSession(c) || c.actual_phase === 'deleted'
          ? el('span')
          : btn('View', 'sm', () => openViewer({ job: c.id }), 'Open this job in a terminal'));
      }
      const tr = rowOf(cells, { right: withView ? [6] : [] });
      if (st.tone === 'live') tr.className = 'is-live';
      return tr;
    });
  }
  function jobTable(data, groups, names) {
    const headers = ['Job', 'Started by', 'State', 'Model', 'Activity', 'Decode'];
    if (canControl) headers.push('');
    const span = headers.length;
    const rows = [];
    for (const g of groups) {
      if (g.label) {
        const tr = el('tr', 'group');
        const td = el('td');
        td.colSpan = span;
        td.append(document.createTextNode(g.label), el('span', 'muted', ' ' + g.total + (g.note ? ' · ' + g.note : '')));
        tr.append(td);
        rows.push(tr);
      }
      rows.push(...jobRows(data, g.list, names, canControl));
      if (g.toggle) {
        const tr = el('tr', 'more');
        const td = el('td');
        td.colSpan = span;
        td.append(el('span', 'muted', 'Showing ' + g.list.length + ' of ' + g.total + ' '), btn(g.all ? 'Show fewer' : 'Show all ' + g.total, 'sm quiet', g.toggle));
        tr.append(td);
        rows.push(tr);
      }
    }
    const wrap = el('div', 'tbl-wrap');
    const t = table(headers, rows, { right: canControl ? [6] : [], titles: { 5: SPEED_HELP } });
    t.className = 'jobs';
    wrap.append(t);
    return wrap;
  }
  function renderWork(data) {
    const target = $('work');
    const items = (data.children && data.children.items) || [];
    const names = nameIndex(data);
    const now = nowOf(data);
    target.replaceChildren();
    const recency = (a, b) => (b.last_active || b.created_at || 0) - (a.last_active || a.created_at || 0);

    const q = workQuery.trim().toLowerCase();
    if (q) {
      const matches = items.filter((c) => [c.id, c.name, c.title, c.parent, names[c.parent], c.backend, c.station, c.actual_phase]
        .some((v) => typeof v === 'string' && v.toLowerCase().includes(q)))
        .sort((a, b) => phaseRank(a.actual_phase) - phaseRank(b.actual_phase) || recency(a, b));
      $('work-count').textContent = plural(matches.length, 'match', 'matches');
      if (!matches.length) { target.append(el('div', 'empty', 'Nothing matches “' + workQuery + '”.')); return; }
      target.append(jobTable(data, [{ list: matches.slice(0, 60), total: matches.length }], names));
      if (matches.length > 60) target.append(el('div', 'group-foot', 'Showing the first 60. Narrow the search to see others.'));
      return;
    }

    const working = items.filter((c) => isWorking(data, c)).sort(recency);
    const waiting = items.filter((c) => !isWorking(data, c) && !isSession(c) && !TERMINAL.includes(c.actual_phase)).sort(recency);
    const sessions = items.filter((c) => isSession(c) && !isWorking(data, c)).sort(recency);
    const history = items.filter((c) => TERMINAL.includes(c.actual_phase));
    const open = working.length + waiting.length + sessions.length;
    $('work-count').textContent = open ? open + ' open' : '';

    const groups = [];
    if (working.length) groups.push({ label: 'Running', list: working, total: working.length });
    if (waiting.length) {
      const shown = waitingAll ? waiting : waiting.slice(0, 6);
      groups.push({ label: 'Waiting', note: 'idle or paused, holding their context', list: shown, total: waiting.length, all: waitingAll,
        toggle: waiting.length > 6 ? () => { waitingAll = !waitingAll; renderWork(lastData); } : null });
    }
    if (groups.length) target.append(jobTable(data, groups, names));

    if (sessions.length) {
      target.append(el('div', 'group-h', 'Interactive sessions'));
      target.lastChild.append(el('span', 'muted', String(sessions.length) + ' · Codex and OpenCode windows registered with CointOS'));
      const grid = el('div', 'sessions');
      for (const c of sessions) {
        const card = el('div', 'session');
        const [model, provider] = backendParts(c.backend);
        card.append(el('div', 'row-title', jobTitle(c)));
        const sub = el('div', 'sub');
        sub.textContent = [c.name, model === 'default' ? provider : model, isNum(c.created_at) ? 'open ' + fmtDur(now - c.created_at) : ''].filter(Boolean).join(' · ');
        card.title = c.id;
        card.append(sub);
        grid.append(card);
      }
      target.append(grid);
    }
    if (!open) target.append(el('div', 'empty', 'No open jobs or sessions.'));
    if (history.length) {
      const byPhase = {};
      for (const c of history) byPhase[c.actual_phase] = (byPhase[c.actual_phase] || 0) + 1;
      target.append(el('div', 'history', 'Finished: ' + Object.entries(byPhase).sort((x, y) => y[1] - x[1])
        .map(([p, n]) => n.toLocaleString() + ' ' + p).join(' · ') + '. Search above to find one.'));
    }
  }

  /* ---------- lower row ---------- */
  function renderUpcoming(data) {
    const target = $('upcoming');
    const now = nowOf(data);
    const all = data.schedules || [];
    const pending = all.filter((s) => s.enabled && !s.finished).sort((a, b) => (isNum(a.next_due) ? a.next_due : Infinity) - (isNum(b.next_due) ? b.next_due : Infinity));
    const finished = all.filter((s) => s.finished).length;
    const disabled = all.filter((s) => !s.enabled && !s.finished).length;
    $('upcoming-count').textContent = pending.length ? String(pending.length) + ' scheduled' : '';
    target.replaceChildren();
    if (!pending.length) target.append(el('div', 'empty', 'Nothing scheduled.'));
    const list = el('div', 'list');
    for (const s of pending.slice(0, 8)) {
      const row = el('div', 'row');
      const id = (s.id || '').replace(/^schedule[.]/, '');
      const dot = id.indexOf('.');
      const main = el('div', 'row-main');
      main.append(el('div', 'row-title', dot > 0 ? id.slice(dot + 1) : id));
      main.append(el('div', 'sub', [dot > 0 ? id.slice(0, dot) : '', (s.cron || 'once') + (s.timezone ? ' ' + s.timezone : '')].filter(Boolean).join(' · ')));
      main.title = s.id || '';
      let endText = 'unscheduled', endCls = 'row-end';
      if (isNum(s.next_due)) {
        const d = s.next_due - now;
        if (d < -120) { endText = 'overdue ' + fmtDur(-d); endCls += ' warn'; }
        else if (d <= 0) endText = 'due now';
        else endText = 'in ' + fmtDur(d);
      }
      const end = el('div', endCls, endText);
      end.title = fmtStamp(s.next_due);
      row.append(main, end);
      list.append(row);
    }
    target.append(list);
    const notes = [];
    if (pending.length > 8) notes.push((pending.length - 8) + ' more later');
    if (finished) notes.push(finished + ' finished one-off');
    if (disabled) notes.push(disabled + ' disabled');
    if (notes.length) target.append(el('div', 'foot-note', notes.join(' · ') + ' not shown'));
  }

  function renderActivity(data) {
    const target = $('activity');
    const now = nowOf(data);
    const names = nameIndex(data);
    const subj = subjects(data);
    const recent = (data.lifecycle && data.lifecycle.recent) || [];
    target.replaceChildren();
    if (!recent.length) { target.append(el('div', 'empty', 'No recent events.')); return; }
    const grouped = [];
    for (const ev of recent) {
      const prev = grouped[grouped.length - 1];
      if (prev && prev.type === ev.type && prev.publisher === ev.publisher && prev.subject === ev.subject) { prev.n += 1; prev.first = ev.at; continue; }
      grouped.push({ type: ev.type, publisher: ev.publisher, subject: ev.subject, at: ev.at, first: ev.at, n: 1 });
    }
    const list = el('div', 'list');
    for (const g of grouped.slice(0, 12)) {
      const row = el('div', 'row');
      const left = el('div', 'ev ' + markerTone(g.type));
      const txt = el('div', 'row-main');
      txt.append(el('div', 'row-title', humanType(g.type) + (g.n > 1 ? ' ×' + g.n : '')));
      const who = g.subject && subj[g.subject] ? subj[g.subject].name : g.subject ? (names[g.subject] || shortId(g.subject)) : '';
      const pub = g.publisher && !['runtime', 'system'].includes(g.publisher) ? (names[g.publisher] || g.publisher) : '';
      const line = [who, pub && pub !== who ? pub : ''].filter(Boolean).join(' · ');
      if (line) txt.append(el('div', 'sub', line));
      left.append(el('span', 'dot'), txt);
      const end = el('div', 'row-end times', fmtAgo(g.at, now));
      end.title = fmtStamp(g.at) + (g.n > 1 ? ' (first ' + fmtClock(g.first) + ')' : '');
      row.append(left, end);
      list.append(row);
    }
    target.append(list);
  }

  function renderTotals(data) {
    const target = $('totals');
    const m = data.metrics || {};
    const mt = m.available ? m.totals : null;
    const c = data.counts || {};
    const src = c.sources || {};
    const now = nowOf(data);
    const health = data.health || {};
    target.replaceChildren();
    const add = (k, v, sub, title) => {
      const d = el('div');
      const top = el('div', 'kv');
      top.append(el('span', '', k), el('b', 'num', v));
      d.append(top);
      if (sub) d.append(el('div', 'gauge-sub', sub));
      if (title) d.title = title;
      target.append(d);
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
    add('Health probe', isNum(health.last_probe_at) ? fmtAgo(health.last_probe_at, now) : 'none recent', '');
  }

  function renderAll(data) {
    roPill.hidden = canControl;
    globalControls.hidden = !canControl;
    renderSummary(data);
    renderAttention(data);
    renderEngine(data);
    renderAgents(data);
    renderWork(data);
    renderUpcoming(data);
    renderActivity(data);
    renderTotals(data);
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
  function openMessageModal(id) { populateSelects(id); $('msg-text').value = ''; dlgMsg.showModal(); $('msg-text').focus(); }
  function openSpawnModal(id) { populateSelects(id); $('spawn-text').value = ''; dlgSpawn.showModal(); $('spawn-text').focus(); }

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

  async function submitScheduler(ev) {
    ev.preventDefault();
    if (!canControl || schedBusy) return;
    const ct = Number(inChunk.value), rt = Number(inRead.value), ss = Number(inSlice.value);
    const fail = (msg) => { schedMsg.className = 'sched-msg err'; schedMsg.textContent = msg; };
    if (!Number.isInteger(ct) || ct <= 0) return fail('Decode chunk must be a positive integer.');
    if (!Number.isInteger(rt) || rt <= 0) return fail('Prefill batch must be a positive integer.');
    if (!Number.isFinite(ss) || ss <= 0) return fail('Slice must be a positive number.');
    schedBusy = true; schedSubmit.disabled = true;
    schedMsg.className = 'sched-msg'; schedMsg.textContent = 'Applying…';
    try {
      const res = await fetch('/dashboard/scheduler', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chunk_tokens: ct, read_chunk_tokens: rt, slice_seconds: ss })
      });
      if (res.status === 401) { canControl = false; fail('Not authorised.'); if (lastData) renderAll(lastData); return; }
      if (!res.ok) return fail('Update failed (' + res.status + ').');
      const updated = await res.json();
      schedDirty = false;
      if (updated && isNum(updated.chunk_tokens)) inChunk.value = String(updated.chunk_tokens);
      if (updated && isNum(updated.read_chunk_tokens)) inRead.value = String(updated.read_chunk_tokens);
      if (updated && isNum(updated.slice_seconds)) inSlice.value = String(updated.slice_seconds);
      schedMsg.className = 'sched-msg ok'; schedMsg.textContent = 'Applied.';
      schedOpen = false;
      showToast('Scheduler updated');
      await refresh();
    } catch (err) {
      fail('Error: ' + err.message);
    } finally {
      schedBusy = false; schedSubmit.disabled = false;
    }
  }

  async function refresh() {
    if (inFlight || pollPaused) return;
    inFlight = true;
    try {
      const res = await fetch('/dashboard/data', { cache: 'no-store' });
      if (res.status === 401) { canControl = false; setConn('err', 'Not authorised'); return; }
      if (!res.ok) { setConn('err', 'Stale · ' + res.status); return; }
      const data = await res.json();
      canControl=Boolean(data.can_control);
      lastData = data;
      renderAll(data);
      setConn('ok', 'Live');
      updatedAt.textContent = new Date().toLocaleTimeString();
    } catch (err) {
      setConn('err', 'Offline · showing last data');
    } finally {
      inFlight = false;
    }
  }

  /* ---------- wiring ---------- */
  for (const input of [inChunk, inRead, inSlice]) input.addEventListener('input', () => { schedDirty = true; });
  schedForm.addEventListener('submit', submitScheduler);
  schedEdit.addEventListener('click', () => { schedOpen = true; schedMsg.textContent = ''; if (lastData) renderEngine(lastData); inChunk.focus(); });
  $('sched-cancel').addEventListener('click', () => { schedOpen = false; schedDirty = false; if (lastData) renderEngine(lastData); });

  liveBtn.addEventListener('click', () => {
    pollPaused = !pollPaused;
    if (pollPaused) setConn('warn', 'Paused');
    else refresh();
  });
  retryBtn.addEventListener('click', () => { pollPaused = false; refresh(); });

  workSearch.addEventListener('input', () => {
    workQuery = workSearch.value;
    workClear.hidden = !workQuery;
    if (lastData) renderWork(lastData);
  });
  workClear.addEventListener('click', () => { workQuery = ''; workSearch.value = ''; workClear.hidden = true; if (lastData) renderWork(lastData); });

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
      dlgMsg.close(); showToast('Message queued for ' + to); await refresh();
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
      dlgSpawn.close(); showToast('Spawned a job for ' + identity); await refresh();
    } catch (err) { showToast('Spawn error: ' + err.message, true); }
  });

  function startPoll() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, SAMPLE_SECONDS * 1000);
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refresh();
  });
  refresh();
  startPoll();
})();
</script>
</body>
</html>
"""
