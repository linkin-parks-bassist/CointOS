"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
import json
import math
import os
import time

from . import storage as dbs, telemetry

_TERMINAL_CONTROLS = {'applied', 'completed', 'done', 'cancelled'}
_TERMINAL_JOB_PHASES = {'complete', 'failed', 'deleted', 'cancelled', 'stopped'}
_TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens')
_METRIC_KEYS = ('requests', 'completed', 'failed', 'uncertain', 'queued',
                'wall_seconds_avg', 'first_output_seconds_avg', 'cache_reuse_ratio',
                'generation_tps_avg', 'prefill_tps_ewma', 'generation_tps_ewma')
_GRANT_KEYS = {'scope', 'mode', 'path', 'access', 'read', 'write', 'execute'}
_COUNT_KEYS = ('queued', 'running', 'completed', 'failed')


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
        schedules.append({
            'id': source['id'], 'kind': source.get('kind', 'timer'),
            'enabled': source.get('enabled', True),
            'cron': source.get('cron') if isinstance(source.get('cron'), str) else None,
            'timezone': source.get('timezone') if isinstance(source.get('timezone'), str) else None,
            'next_due': due if type(due) in (int, float) and math.isfinite(due) else None,
        })
    return schedules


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
        recent = [dict(row) for row in db.execute('SELECT id, type, at FROM events ORDER BY seq DESC LIMIT 20')]
        delivery_rows = list(db.execute('SELECT target, status, COUNT(*) AS n FROM deliveries GROUP BY target, status'))
        scheduled_jobs = dbs.objects(db, 'scheduled_jobs')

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
                 'created_at': job.get('created_at'), **executions[job['id']]}
        children.append(child)
        children_by_parent.setdefault(child['parent'], []).append(child)
    views = []
    for identity in identities:
        ident = identity['id']
        own_children = children_by_parent.get(ident, [])
        views.append({
            'id': ident, 'name': identity.get('definition', {}).get('name', ident),
            'instance': identity['instance'], **executions[identity['instance']],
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
  --bg:#f3f6fa;
  --bg-2:#edf2f8;
  --surface:#ffffff;
  --surface-2:#f8fafc;
  --ink:#132137;
  --ink-2:#3c506b;
  --ink-3:#53657e;
  --line:#dce4ef;
  --line-2:#c5d1e1;
  --rose:#2358d5;
  --rose-deep:#1943ab;
  --rose-bg:#edf3ff;
  --rose-line:#c5d6ff;
  --active:#0f766e;
  --active-bright:#14b8a6;
  --active-bg:#f0fdfa;
  --active-line:#99f6e4;
  --dark:#14223b;
  --dark-2:#1e304c;
  --dark-line:#344561;
  --dark-ink:#f1f6ff;
  --dark-2ink:#b5c6e4;
  --dark-3ink:#a4b6d5;
  --ok:#1e7a49;
  --ok-bg:#ecf7f0;
  --ok-line:#bce3ca;
  --ok-bright:#5ee09b;
  --warn:#a96300;
  --warn-bg:#fef6e8;
  --warn-line:#f0d29c;
  --danger:#c22540;
  --danger-bg:#fdecef;
  --danger-line:#f2bcc6;
  --r:10px;
  --r-sm:7px;
  --r-xs:5px;
  --sh:0 1px 2px rgba(27,24,30,.05);
  --sh-md:0 6px 20px rgba(27,24,30,.07),0 1px 3px rgba(27,24,30,.04);
  --sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --mono:ui-monospace,"SFMono-Regular","JetBrains Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box;}
[hidden] { display: none !important; }
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font:13.5px/1.45 var(--sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;}

/* Header */
.topbar{
  position:sticky;top:0;z-index:30;
  background:rgba(255,255,255,.96);backdrop-filter:blur(10px);
  border-bottom:1px solid var(--line);
}
.topbar-in{
  max-width:1480px;margin:0 auto;padding:10px 22px;
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
}
.brand{display:flex;align-items:center;gap:10px;}

h1{margin:0;font-size:18px;font-weight:850;letter-spacing:-.04em;line-height:1;}
.live-btn{
  display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;
  font:650 11.5px/1.3 var(--sans);background:var(--ok-bg);border:1px solid var(--ok-line);
  color:var(--ok);cursor:pointer;box-shadow:none;
}
.live-btn.warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn);}
.live-btn.err{background:var(--danger-bg);border-color:var(--danger-line);color:var(--danger);}
.live-btn:hover{filter:brightness(.97);}
.dot{width:6px;height:6px;border-radius:50%;background:currentColor;display:inline-block;flex-shrink:0;}
.dot.pulse{animation:pulse 1.8s ease-in-out infinite;}
@keyframes pulse{0%,100%{opacity:1;transform:scale(1);}50%{opacity:.35;transform:scale(.8);}}
.ts{font:500 11.5px/1 var(--mono);color:var(--ink-3);}
.top-right{display:flex;align-items:center;gap:6px;flex-wrap:wrap;}

/* Buttons */
button{
  appearance:none;border:1px solid var(--line-2);background:var(--surface);color:var(--ink);
  border-radius:var(--r-sm);padding:5px 10px;font:600 12px/1.25 var(--sans);
  cursor:pointer;display:inline-flex;align-items:center;gap:5px;white-space:nowrap;
  box-shadow:var(--sh);transition:border-color .12s,background .12s,color .12s;
}
button:hover:not(:disabled){border-color:var(--rose);color:var(--rose-deep);background:var(--rose-bg);}
button:disabled{opacity:.45;cursor:not-allowed;}
button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{
  outline:2px solid var(--rose);outline-offset:2px;
}
button.primary{background:var(--dark);border-color:var(--dark);color:#fff;}
button.primary:hover:not(:disabled){background:var(--rose-deep);border-color:var(--rose-deep);color:#fff;}
button.rose{background:var(--rose);border-color:var(--rose);color:#fff;}
button.rose:hover:not(:disabled){background:var(--rose-deep);border-color:var(--rose-deep);color:#fff;}
button.ghost{background:transparent;border-color:transparent;box-shadow:none;color:var(--ink-2);}
button.ghost:hover:not(:disabled){background:var(--bg-2);color:var(--ink);border-color:transparent;}
button.xs{padding:3px 8px;font-size:11.5px;border-radius:var(--r-xs);}

/* Main container */
main{max-width:1480px;margin:0 auto;padding:16px 22px 48px;display:flex;flex-direction:column;gap:18px;}

/* Unified Telemetry Instrument Bar */
.inst-bar{
  background:var(--dark);color:var(--dark-ink);border-radius:var(--r);
  border:1px solid var(--dark-line);
  display:grid;grid-template-columns:1.15fr 1.15fr 1.25fr 1fr;
  overflow:hidden;
}
@media (max-width:1100px){.inst-bar{grid-template-columns:repeat(2,1fr);}}
@media (max-width:600px){.inst-bar{grid-template-columns:1fr;}}
.inst-seg{
  padding:12px 16px;display:flex;flex-direction:column;gap:4px;min-width:0;
  border-right:1px solid var(--dark-line);
}
.inst-seg:last-child{border-right:none;}
.inst-top{display:flex;align-items:center;justify-content:space-between;gap:8px;}
.inst-k{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--dark-3ink);}
.inst-meta{font:500 11px/1.2 var(--mono);color:var(--dark-2ink);}
.inst-row{display:flex;align-items:flex-end;justify-content:space-between;gap:10px;}
.inst-v{font-size:21px;font-weight:800;letter-spacing:-.035em;line-height:1.1;color:#fff;}
.inst-sub{font-size:11.5px;color:var(--dark-2ink);overflow-wrap:anywhere;}
.spark{width:76px;height:24px;flex-shrink:0;overflow:visible;}
.spark-area{fill:rgba(97,149,255,.22);}
.spark-line{fill:none;stroke:var(--rose);stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;}
.spark.green .spark-area{fill:rgba(94,224,155,.18);}
.spark.green .spark-line{stroke:var(--ok-bright);}
.mini-bars{margin-top:4px;}
.mbar-track{height:5px;border-radius:999px;background:var(--dark-2);overflow:hidden;}
.mbar-fill{height:100%;border-radius:999px;background:var(--rose);}

/* Section headers */
.sec-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin-bottom:8px;flex-wrap:wrap;}
h2{margin:0;font-size:13px;font-weight:800;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-2);}
.sec-sub{font-size:12px;color:var(--ink-3);}

/* HERO: Persistent Agents */
.agents-grid{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:14px;
}
article.agent{
  background:var(--surface);border:1px solid var(--line);border-radius:var(--r);
  padding:15px 16px 13px;box-shadow:var(--sh);
  display:flex;flex-direction:column;gap:10px;position:relative;
  transition:border-color .15s,box-shadow .15s;
}
article.agent.is-running{
  border-color:var(--active-bright);
  box-shadow:0 0 0 1px var(--active-line),0 6px 18px rgba(15,118,110,.08);
  background:linear-gradient(180deg,var(--active-bg) 0%,#ffffff 34%);
}
article.agent.is-paused{border-color:var(--warn-line);}
article.agent.is-stopped,article.agent.is-exhausted{border-color:var(--danger-line);}

.ag-head{display:flex;align-items:center;justify-content:space-between;gap:10px;}
.ag-name{font-size:17px;font-weight:800;letter-spacing:-.03em;color:var(--ink);line-height:1.2;}
.ag-pills{display:flex;align-items:center;gap:5px;flex-wrap:wrap;}

.pill{
  display:inline-flex;align-items:center;gap:5px;
  padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;
  letter-spacing:.02em;text-transform:uppercase;white-space:nowrap;
  border:1px solid var(--line-2);background:var(--bg-2);color:var(--ink-2);
}
.pill.ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok);}
.pill.running{background:var(--active);border-color:var(--active);color:#fff;}
.pill.warn{background:var(--warn-bg);border-color:var(--warn-line);color:var(--warn);}
.pill.danger{background:var(--danger-bg);border-color:var(--danger-line);color:var(--danger);}
.pill.rose{background:var(--active-bg);border-color:var(--active-line);color:var(--active);}

/* Live focal readout inside agent card */
.ag-live{
  display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap;
  padding:10px 12px;border-radius:var(--r-sm);
  background:var(--active-bg);border:1px solid var(--active-line);
}
.ag-live-ctx{font:500 12px/1.35 var(--mono);color:var(--ink-2);}
.ag-quiet{
  display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
  padding:8px 11px;border-radius:var(--r-sm);
  background:var(--surface-2);border:1px solid var(--line);
  font:500 12px/1.35 var(--mono);color:var(--ink-2);
}
.ag-quiet strong{color:var(--ink);font-weight:700;}

.ag-foot{
  display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
  font-size:12px;color:var(--ink-3);
}
.ag-foot-left{display:flex;align-items:center;gap:8px;flex-wrap:wrap;}
.link-chip{
  color:var(--ink-2);font-weight:600;cursor:pointer;text-decoration:none;
  padding:1px 6px;border-radius:4px;background:var(--bg-2);font-size:11.5px;
}
.link-chip:hover{background:var(--rose-bg);color:var(--rose-deep);}

.ag-details{
  font-size:11.5px;color:var(--ink-3);border-top:1px dashed var(--line);padding-top:8px;
}
.ag-details summary{cursor:pointer;font-weight:600;color:var(--ink-3);user-select:none;list-style:none;}
.ag-details summary::-webkit-details-marker{display:none;}
.ag-details summary:hover{color:var(--ink);}
.ag-det-grid{
  margin-top:7px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 12px;
  font-family:var(--mono);font-size:11px;color:var(--ink-2);
}

.ag-actions{
  display:flex;align-items:center;gap:6px;flex-wrap:wrap;
  margin-top:auto;padding-top:10px;border-top:1px solid var(--line);
}
.ag-actions .sp{flex:1;}

/* Panels */
.panel{
  background:var(--surface);border:1px solid var(--line);border-radius:var(--r);
  padding:14px 16px;box-shadow:var(--sh);min-width:0;
}

/* Ephemera toolbar */
.toolbar{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;}
.tabs{display:inline-flex;background:var(--bg-2);padding:2px;border-radius:var(--r-sm);border:1px solid var(--line);gap:2px;flex-wrap:wrap;}
.tab{
  border:none;background:transparent;box-shadow:none;color:var(--ink-2);
  padding:4px 9px;border-radius:var(--r-xs);font-size:12px;font-weight:650;
}
.tab:hover:not(:disabled){background:rgba(255,255,255,.7);color:var(--ink);border:none;}
.tab.active{background:var(--surface);color:var(--ink);box-shadow:var(--sh);}
.tab .cnt{font:600 10.5px/1 var(--mono);color:var(--ink-3);margin-left:3px;}
.tab.active .cnt{color:var(--rose-deep);}
.search-in{
  width:220px;max-width:100%;padding:5px 9px;font-size:12px;
  border:1px solid var(--line-2);border-radius:var(--r-xs);background:var(--surface);color:var(--ink);
}

/* Tables */
.tbl-wrap{overflow-x:auto;}
table{width:100%;border-collapse:collapse;font-size:12px;}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:middle;}
th{
  font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-3);
  font-weight:750;white-space:nowrap;border-bottom:1px solid var(--line-2);
}
tbody tr:hover{background:var(--surface-2);}
tbody tr:last-child td{border-bottom:none;}
.mono{font-family:var(--mono);font-size:11.5px;}
.muted{color:var(--ink-3);}
.copy-id{
  font:500 11px/1.2 var(--mono);color:var(--ink-2);background:var(--bg-2);
  padding:2px 5px;border-radius:4px;cursor:pointer;white-space:nowrap;
}
.copy-id:hover{background:var(--rose-bg);color:var(--rose-deep);}
.tbl-foot{
  display:flex;align-items:center;justify-content:space-between;gap:8px;
  margin-top:8px;padding-top:8px;border-top:1px solid var(--line);font-size:11.5px;color:var(--ink-3);
}

/* Bottom 3-column Utility Row */
.ops-grid{display:grid;grid-template-columns:1.1fr 1fr 1fr;gap:14px;align-items:start;}
@media (max-width:1180px){.ops-grid{grid-template-columns:1fr 1fr;}}
@media (max-width:780px){.ops-grid{grid-template-columns:1fr;}}

.sched-form{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin-top:8px;}
.sched-form label{
  display:flex;flex-direction:column;gap:3px;
  font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-3);
}
input[type="number"],select,textarea{
  background:var(--surface);color:var(--ink);border:1px solid var(--line-2);
  border-radius:var(--r-xs);padding:5px 8px;font:550 12.5px/1.3 var(--sans);
}
input[type="number"]{width:96px;font-family:var(--mono);}
.sched-msg{font-size:11.5px;font-weight:600;margin-top:6px;min-height:15px;}
.sched-msg.err{color:var(--danger);}
.sched-msg.ok{color:var(--ok);}

.kv-list{
  margin-top:12px;padding-top:10px;border-top:1px solid var(--line);
  display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 12px;font-size:12px;
}
.kv-item{display:flex;flex-direction:column;gap:1px;min-width:0;}
.kv-item span{font-size:10.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-3);font-weight:700;}
.kv-item b{font-family:var(--mono);font-size:12.5px;color:var(--ink);font-weight:700;overflow-wrap:anywhere;}
.note{font-size:11px;color:var(--ink-3);margin-top:8px;line-height:1.35;}

/* Compact event log & schedule list */
.log-list{display:flex;flex-direction:column;max-height:310px;overflow-y:auto;}
.log-row{
  display:flex;align-items:center;justify-content:space-between;gap:8px;
  padding:5px 2px;border-bottom:1px solid var(--line);font-size:12px;
}
.log-row:last-child{border-bottom:none;}
.log-left{display:flex;align-items:center;gap:8px;min-width:0;}
.log-time{font:500 11px/1 var(--mono);color:var(--ink-3);white-space:nowrap;}
.sched-row{
  display:flex;align-items:center;justify-content:space-between;gap:8px;
  padding:6px 2px;border-bottom:1px solid var(--line);font-size:12px;
}
.sched-row:last-child{border-bottom:none;}
.sched-main{min-width:0;}
.sched-name{font:600 12px/1.25 var(--mono);color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.sched-meta{font:500 11px/1.2 var(--mono);color:var(--ink-3);margin-top:2px;}
.sched-due{text-align:right;white-space:nowrap;flex-shrink:0;}
.sched-eta{font-weight:700;font-size:12px;color:var(--ink);}

.empty{padding:16px;border-radius:var(--r-sm);border:1px dashed var(--line-2);color:var(--ink-3);text-align:center;font-size:12.5px;}

/* Modals & Toast */
dialog{
  border:1px solid var(--line-2);border-radius:var(--r);padding:0;
  width:min(480px,calc(100vw - 28px));background:var(--surface);color:var(--ink);
  box-shadow:0 24px 60px rgba(27,24,30,.24);
}
dialog::backdrop{background:rgba(27,24,30,.45);backdrop-filter:blur(2px);}
.dlg-head{padding:12px 16px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;}
.dlg-head h3{margin:0;font-size:14.5px;font-weight:800;}
.dlg-body{padding:14px 16px;display:flex;flex-direction:column;gap:10px;}
.field{display:flex;flex-direction:column;gap:4px;}
.field label{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-3);}
.field textarea{min-height:96px;resize:vertical;}
.dlg-foot{padding:10px 16px;border-top:1px solid var(--line);background:var(--surface-2);display:flex;justify-content:flex-end;gap:8px;}

.toast{
  position:fixed;right:20px;bottom:20px;z-index:60;
  background:var(--dark);color:var(--dark-ink);border:1px solid var(--dark-line);
  border-radius:var(--r-sm);padding:9px 13px;font-size:12px;font-weight:600;
  box-shadow:var(--sh-md);max-width:380px;opacity:0;transform:translateY(6px);
  pointer-events:none;transition:opacity .16s,transform .16s;
}
.toast.show{opacity:1;transform:translateY(0);}
.toast.err{background:#4b1521;border-color:var(--rose);}

/* Workspace structure and inference table */
.workspace-nav{max-width:1280px;margin:auto;padding:0 28px;display:flex;gap:24px;overflow:auto;white-space:nowrap;}
.workspace-nav a{padding:10px 0;color:var(--ink-2);text-decoration:none;font-weight:650;}
.workspace-nav a:hover,.workspace-nav a:focus-visible{color:var(--rose);text-decoration:underline;text-underline-offset:4px;}
.topbar-in{max-width:1280px;padding:14px 28px 5px;}
main{max-width:1280px;padding:26px 28px 48px;gap:26px;}
.workspace-section,#inference{scroll-margin-top:120px;}
.inference-panel{border:1px solid var(--line);border-radius:14px;background:var(--surface);overflow:hidden;}
.inference-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;background:#eaf1ff;padding:20px 24px;}
.inference-head h2{font-size:29px;font-weight:740;letter-spacing:-.035em;text-transform:none;}
.inference-head p{margin:3px 0 0;color:var(--ink-2);}
.inference-now{padding:5px 10px;background:#fff;border:1px solid var(--line);border-radius:7px;white-space:nowrap;font-weight:650;}
#inference-rates th,#inference-rates td{padding:11px 24px;}
#inference-rates th{background:var(--surface-2);text-transform:none;letter-spacing:0;font-size:12px;}
#inference-rates td:not(:first-child),#inference-rates th:not(:first-child){text-align:right;white-space:nowrap;}
.inference-agent{display:grid;gap:2px;}
.inference-agent strong{font-size:14px;}
.phase-number{font-family:var(--mono);font-size:19px;font-weight:700;letter-spacing:-.035em;}
.narrow-live{display:none;}
.sec-head h2,.toolbar h2{font-size:19px;letter-spacing:-.02em;text-transform:none;}
.agents-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));}
article.agent.is-running{background:var(--surface);border-color:var(--active-line);box-shadow:inset 3px 0 var(--active-bright);}
.ag-live,.ag-quiet{padding:7px 0;background:transparent;border:0;gap:4px;}
.ag-live-ctx,.ag-quiet{font-family:var(--sans);}
.ag-head .pill{letter-spacing:0;text-transform:none;}
.ag-foot .link-chip{margin-left:auto;}
.inst-bar{background:var(--surface);color:var(--ink);border-color:var(--line);}
.inst-seg{border-color:var(--line);}
.inst-k,.inst-meta,.inst-sub{color:var(--ink-2);}
.inst-v{color:var(--ink);font-size:18px;}
.mbar-track{background:var(--bg-2);}
@media(max-width:640px){
  main,.topbar-in,.workspace-nav{padding-left:14px;padding-right:14px;}
  .workspace-nav{gap:0 15px;flex-wrap:wrap;}
  .workspace-nav a{padding:6px 0;}
  .inference-head{padding:14px;}
  .inference-head h2{font-size:23px;}
  #inference-rates th,#inference-rates td{padding:9px 8px;}
  #inference-rates th:last-child,#inference-rates td:last-child{display:none;}
  .inference-agent{overflow-wrap:anywhere;}
  .narrow-live{display:block;font-size:10px;}
  .inference-now{white-space:normal;text-align:right;}
  .phase-number{font-size:16px;}
}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-in">
    <div class="brand">

      <h1>CointOS</h1>
      <button id="live-btn" type="button" class="live-btn warn" title="Pause or resume dashboard updates">
        <span id="conn-dot" class="dot pulse"></span><span id="conn-status">Connecting…</span>
      </button>
      <span id="updated-at" class="ts"></span>
      <span id="ro-pill" class="pill" hidden>Read-only</span>
    </div>
    <div class="top-right">
      <button id="retry-btn" type="button" class="xs rose" hidden>Retry</button>
      <span id="global-controls" class="top-right" hidden>
        <button id="btn-msg-open" type="button" class="primary">Message</button>
        <button id="btn-spawn-open" type="button">Spawn</button>
        <button id="btn-pause-all" type="button" class="ghost">Pause all</button>
        <button id="btn-resume-all" type="button" class="ghost">Resume all</button>
      </span>
    </div>
  </div>
  <nav class="workspace-nav" aria-label="Dashboard sections">
    <a href="#inference">Inference</a><a href="#agents">Agents</a><a href="#work">Jobs &amp; sessions</a><a href="#system">System</a><a href="#activity">Activity</a>
  </nav>
</header>

<main>
  <section id="inference" class="inference-panel" aria-labelledby="inference-title">
    <div class="inference-head">
      <div>
        <h2 id="inference-title">Inference</h2>
        <p>Smoothed token rates. Prefill processes new input; decode generates output.</p>
      </div>
      <div id="inference-now" class="inference-now"></div>
    </div>
    <div id="inference-rates"></div>
  </section>

  <section id="agents" class="workspace-section">
    <div class="sec-head">
      <h2>Agents</h2>
      <span id="agents-sub" class="sec-sub"></span>
    </div>
    <div id="cards" class="agents-grid"></div>
  </section>

  <section id="work" class="panel workspace-section">
    <div class="toolbar">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
        <h2>Jobs &amp; sessions</h2>
        <div id="eph-tabs" class="tabs" role="tablist">
          <button type="button" class="tab active" data-tab="active">Active <span id="cnt-active" class="cnt">0</span></button>
          <button type="button" class="tab" data-tab="jobs">Jobs <span id="cnt-jobs" class="cnt">0</span></button>
          <button type="button" class="tab" data-tab="interactive">Interactive <span id="cnt-interactive" class="cnt">0</span></button>
          <button type="button" class="tab" data-tab="all">All <span id="cnt-all" class="cnt">0</span></button>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        <input id="eph-search" class="search-in" type="search" placeholder="Search jobs and sessions" aria-label="Search jobs and sessions">
        <button id="eph-clear" type="button" class="xs ghost" hidden>Clear</button>
      </div>
    </div>
    <div id="ephemera"></div>
  </section>

  <section id="system" class="workspace-section">
    <div class="sec-head"><h2>System</h2></div>
  <section class="inst-bar" aria-label="Live telemetry">
    <div class="inst-seg">
      <div class="inst-top"><span class="inst-k">Local Generation</span><span id="inst-ewma" class="inst-meta">—</span></div>
      <div class="inst-row">
        <div>
          <div id="inst-tps" class="inst-v">unavailable</div>
          <div id="inst-tps-sub" class="inst-sub">Sum of active local agents</div>
        </div>
        <svg class="spark" viewBox="0 0 76 24" preserveAspectRatio="none" aria-hidden="true">
          <path id="spark-tps-area" class="spark-area" d=""></path>
          <path id="spark-tps-line" class="spark-line" d=""></path>
        </svg>
      </div>
    </div>
    <div class="inst-seg">
      <div class="inst-top"><span class="inst-k">GPU</span><span id="inst-gpu-meta" class="inst-meta">—</span></div>
      <div class="inst-row">
        <div>
          <div id="inst-gpu" class="inst-v">unavailable</div>
          <div id="inst-gpu-sub" class="inst-sub">Temperature and power</div>
        </div>
        <svg class="spark green" viewBox="0 0 76 24" preserveAspectRatio="none" aria-hidden="true">
          <path id="spark-gpu-area" class="spark-area" d=""></path>
          <path id="spark-gpu-line" class="spark-line" d=""></path>
        </svg>
      </div>
    </div>
    <div class="inst-seg">
      <div class="inst-top"><span class="inst-k">Unified Memory</span><span id="inst-headroom" class="inst-meta">headroom —</span></div>
      <div id="inst-ram" class="inst-v">unavailable</div>
      <div class="mini-bars">
        <div class="mbar-track"><div id="bar-ram" class="mbar-fill" style="width:0%"></div></div>
      </div>
      <div id="inst-mem-sub" class="inst-sub">Available system memory</div>
    </div>
    <div class="inst-seg">
      <div class="inst-top"><span class="inst-k">Runtime</span><span id="inst-src" class="inst-meta">Sources —</span></div>
      <div id="inst-reuse" class="inst-v">unavailable</div>
      <div id="inst-rt-sub" class="inst-sub">Cache reuse · completed avg</div>
    </div>
  </section>

  </section>
  <div id="activity" class="ops-grid workspace-section">
    <section class="panel">
      <div class="sec-head">
        <h2>Scheduler &amp; Runtime</h2>
        <button id="btn-discover" type="button" class="xs" hidden>Discover models</button>
      </div>
      <div id="sched-view" style="font-size:12px;color:var(--ink-2);"></div>
      <form id="sched-form" class="sched-form" hidden>
        <label>Chunk<input id="in-chunk" type="number" min="1" step="1" required></label>
        <label>Prefill<input id="in-read" type="number" min="1" step="1" required></label>
        <label>Slice (s)<input id="in-slice" type="number" min="0.01" step="any" required></label>
        <button id="sched-submit" type="submit" class="primary">Apply</button>
      </form>
      <div id="sched-msg" class="sched-msg"></div>
      <div id="rt-details" class="kv-list"></div>
      <div id="model-footprints"></div>
    </section>

    <section class="panel">
      <div class="sec-head">
        <h2>Schedules</h2>
        <span id="schedules-sub" class="sec-sub"></span>
      </div>
      <div id="schedules"></div>
    </section>

    <section class="panel">
      <div class="sec-head">
        <h2>Recent Events</h2>
        <span id="lifecycle-sub" class="sec-sub"></span>
      </div>
      <div id="lifecycle"></div>
    </section>
  </div>
</main>

<dialog id="dlg-message">
  <form id="form-message">
    <div class="dlg-head"><h3>Send Message</h3><button type="button" class="xs ghost" data-close="dlg-message">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="msg-to">Agent</label><select id="msg-to" required></select></div>
      <div class="field"><label for="msg-text">Message</label><textarea id="msg-text" placeholder="Message to deliver…" required></textarea></div>
    </div>
    <div class="dlg-foot">
      <button type="button" data-close="dlg-message">Cancel</button>
      <button type="submit" class="rose">Send</button>
    </div>
  </form>
</dialog>

<dialog id="dlg-spawn">
  <form id="form-spawn">
    <div class="dlg-head"><h3>Spawn Ephemeral Job</h3><button type="button" class="xs ghost" data-close="dlg-spawn">Close</button></div>
    <div class="dlg-body">
      <div class="field"><label for="spawn-id">Parent Agent</label><select id="spawn-id" required></select></div>
      <div class="field"><label for="spawn-backend">Backend (optional)</label><select id="spawn-backend"><option value="">Default for agent</option></select></div>
      <div class="field"><label for="spawn-text">Task</label><textarea id="spawn-text" placeholder="One-shot job prompt…" required></textarea></div>
    </div>
    <div class="dlg-foot">
      <button type="button" data-close="dlg-spawn">Cancel</button>
      <button type="submit" class="rose">Spawn</button>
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
  let lastOkMs = 0;
  let schedDirty = false;
  let schedBusy = false;
  let ephTab = 'active';
  let ephQuery = '';
  let ephShowAll = false;
  let schedShowAll = false;
  let toastTimer = null;
  const openDetails = new Set();
  const inflightIds = new Set();
  const tpsHist = [];
  const gpuHist = [];
  const MAX_HIST = 45;

  const $ = (id) => document.getElementById(id);
  const liveBtn = $('live-btn');
  const connDot = $('conn-dot');
  const connStatus = $('conn-status');
  const roPill = $('ro-pill');
  const retryBtn = $('retry-btn');
  const updatedAt = $('updated-at');
  const globalControls = $('global-controls');
  const cardsEl = $('cards');
  const schedView = $('sched-view');
  const schedForm = $('sched-form');
  const inChunk = $('in-chunk');
  const inSlice = $('in-slice');
  const inRead = $('in-read');
  const schedSubmit = $('sched-submit');
  const schedMsg = $('sched-msg');
  const rtDetails = $('rt-details');
  const modelFootprints = $('model-footprints');
  const ephemeraEl = $('ephemera');
  const schedulesEl = $('schedules');
  const lifecycleEl = $('lifecycle');
  const ephSearch = $('eph-search');
  const ephClear = $('eph-clear');
  const btnDiscover = $('btn-discover');
  const dlgMsg = $('dlg-message');
  const dlgSpawn = $('dlg-spawn');
  const toastEl = $('toast');

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function showToast(msg, isErr) {
    toastEl.textContent = msg;
    toastEl.className = 'toast show' + (isErr ? ' err' : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.className = 'toast'; }, 3400);
  }

  function copyText(text, label) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => showToast('Copied ' + (label || text))).catch(() => {});
    }
  }

  function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }
  function fmtNum(v, d) { return isNum(v) ? (d ? v.toFixed(d) : Math.round(v).toLocaleString()) : 'unavailable'; }
  function fmtCompact(v) {
    if (!isNum(v)) return 'unavailable';
    const a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return (v / 1e6).toFixed(1) + 'M';
    if (a >= 1e4) return (v / 1e3).toFixed(1) + 'k';
    return Math.round(v).toLocaleString();
  }
  function fmtRate(v) { return isNum(v) ? v.toFixed(1) + ' tok/s' : 'unavailable'; }
  function fmtPct(v) { return isNum(v) ? v.toFixed(1) + '%' : 'unavailable'; }
  function fmtBytes(b) {
    if (!isNum(b) || b < 0) return 'unavailable';
    const u = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let i = 0, v = b;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i === 0 ? Math.round(v) : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + u[i];
  }
  function fmtTime(ts) {
    if (!isNum(ts)) return 'unavailable';
    return new Date(ts < 1e12 ? ts * 1000 : ts).toLocaleTimeString();
  }
  function fmtDateTime(ts) {
    if (!isNum(ts)) return 'unavailable';
    return new Date(ts < 1e12 ? ts * 1000 : ts).toLocaleString();
  }
  function fmtAge(ts, nowSec) {
    if (!isNum(ts)) return 'unknown';
    const s = Math.max(0, Math.floor((isNum(nowSec) ? nowSec : Date.now() / 1000) - ts));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + (s % 60) + 's';
    if (s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
    return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
  }
  function fmtEta(ts, nowSec) {
    if (!isNum(ts)) return 'unavailable';
    const diff = Math.floor(ts - (isNum(nowSec) ? nowSec : Date.now() / 1000));
    if (diff <= 0) return 'due now';
    if (diff < 60) return 'in ' + diff + 's';
    if (diff < 3600) return 'in ' + Math.floor(diff / 60) + 'm';
    if (diff < 86400) return 'in ' + Math.floor(diff / 3600) + 'h ' + Math.floor((diff % 3600) / 60) + 'm';
    return 'in ' + Math.floor(diff / 86400) + 'd ' + Math.floor((diff % 86400) / 3600) + 'h';
  }
  function shortId(id) {
    if (!id || typeof id !== 'string') return 'unknown';
    if (id.length <= 16) return id;
    return id.slice(0, 10) + '…' + id.slice(-4);
  }
  function makeCopyId(id) {
    const s = el('span', 'copy-id', shortId(id));
    s.title = id + ' (click to copy)';
    s.addEventListener('click', () => copyText(id, shortId(id)));
    return s;
  }

  const phaseRateHelp = 'Smoothed over completed requests. Each measured phase updates separately, with 25% weight on the new sample.';
  function fmtInstSpeed(ic, im) {
    const rates = [];
    if (im && isNum(im.prefill_tps_ewma)) rates.push('Prefill ' + fmtRate(im.prefill_tps_ewma));
    if (im && isNum(im.generation_tps_ewma)) rates.push('Decode ' + fmtRate(im.generation_tps_ewma));
    if (rates.length) return rates.join(' · ');
    if (ic && ic.active && isNum(ic.active_decode_tps)) return 'Live decode ' + fmtRate(ic.active_decode_tps);
    if (ic && ic.active && isNum(ic.reading) && ic.reading > 0) return 'Prefilling';
    if (ic && ic.active) return 'Waiting for request timing';
    return 'No timing samples';
  }
  function fmtRequestCounts(counts) {
    const fields = [['queued', 'queued'], ['running', 'running'], ['completed', 'completed'], ['failed', 'failed']];
    const reported = fields.filter(([key]) => counts && isNum(counts[key]));
    if (!reported.length) return '—';
    return reported.filter(([key]) => counts[key] > 0)
      .map(([key, label]) => fmtNum(counts[key]) + ' ' + label).join(' · ') || 'No requests';
  }
  function fmtInstCtx(ic, im) {
    if (ic && ic.active) {
      const parts = [];
      if (isNum(ic.prompt_tokens)) parts.push('prompt ' + fmtCompact(ic.prompt_tokens));
      if (isNum(ic.generated_tokens)) parts.push('gen ' + fmtCompact(ic.generated_tokens));
      if (isNum(ic.cache_tokens)) parts.push('cache ' + fmtCompact(ic.cache_tokens));
      if (parts.length) return 'Live tokens: ' + parts.join(' · ');
    }
    const latest = im && im.tokens && im.tokens.latest;
    if (latest && (isNum(latest.prompt_tokens) || isNum(latest.completion_tokens) || isNum(latest.cached_tokens))) {
      const parts = [];
      if (isNum(latest.prompt_tokens)) parts.push('prompt ' + fmtCompact(latest.prompt_tokens));
      if (isNum(latest.completion_tokens)) parts.push('out ' + fmtCompact(latest.completion_tokens));
      if (isNum(latest.cached_tokens)) parts.push('cached ' + fmtCompact(latest.cached_tokens));
      return 'Last reported tokens: ' + parts.join(' · ');
    }
    if (ic && (isNum(ic.last_prefill_tokens) || isNum(ic.last_cache_tokens))) {
      const parts = [];
      if (isNum(ic.last_prefill_tokens)) parts.push('prefill ' + fmtCompact(ic.last_prefill_tokens));
      if (isNum(ic.last_cache_tokens)) parts.push('cache ' + fmtCompact(ic.last_cache_tokens));
      return 'Last chunk tokens: ' + parts.join(' · ');
    }
    return 'No token counts reported';
  }


  function phaseClass(p) {
    if (p === 'running') return 'running';
    if (p === 'active' || p === 'idle' || p === 'queued' || p === 'complete') return 'ok';
    if (p === 'paused' || p === 'creating' || p === 'unknown' || p === 'interrupted') return 'warn';
    if (p === 'stopped' || p === 'deleted' || p === 'failed') return 'danger';
    return '';
  }

  function updateSpark(lineId, areaId, arr, maxCap) {
    const line = $(lineId), area = $(areaId);
    if (!line || !area || !arr.length) return;
    const series = arr.length === 1 ? [arr[0], arr[0]] : arr;
    const w = 76, h = 22, pad = 2;
    const hi = maxCap || Math.max(1, ...series) * 1.15;
    const pts = series.map((v, i) => [
      ((i / (series.length - 1)) * w).toFixed(1),
      (h - pad - (Math.max(0, Math.min(hi, v)) / hi) * (h - pad * 2)).toFixed(1)
    ]);
    const dLine = 'M' + pts.map((p) => p[0] + ',' + p[1]).join(' L');
    line.setAttribute('d', dLine);
    area.setAttribute('d', dLine + ' L' + w + ',' + h + ' L0,' + h + ' Z');
  }

  function makeTable(headers, rows) {
    const wrap = el('div', 'tbl-wrap');
    const tbl = el('table');
    const trH = el('tr');
    for (const h of headers) trH.append(el('th', '', h));
    const thead = el('thead');
    thead.append(trH);
    const tbody = el('tbody');
    for (const r of rows) {
      const tr = el('tr');
      for (const cell of r) {
        const td = el('td');
        if (cell instanceof Node) td.append(cell);
        else td.textContent = cell !== undefined && cell !== null ? String(cell) : 'unavailable';
        tr.append(td);
      }
      tbody.append(tr);
    }
    tbl.append(thead, tbody);
    wrap.append(tbl);
    return wrap;
  }

  function setConn(state, text) {
    liveBtn.className = 'live-btn' + (state === 'err' ? ' err' : state === 'warn' ? ' warn' : '');
    connDot.className = 'dot' + (state === 'ok' && !pollPaused ? ' pulse' : '');
    connStatus.textContent = text;
    retryBtn.hidden = state !== 'err';
  }

  function renderInference(data) {
    const metrics = (data.metrics && data.metrics.instances) || {};
    const telemetry = data.telemetry || {};
    const agents = telemetry.instances || {};
    const rows = (data.identities || []).map((identity) => {
      const measured = metrics[identity.instance] || {};
      const live = agents[identity.instance] || {};
      const rate = (value) => el('span', 'phase-number', isNum(value) ? value.toFixed(1) : '—');
      const name = el('div', 'inference-agent');
      name.append(el('strong', '', identity.name || identity.id));
      if (identity.backend) name.append(el('span', 'muted', identity.backend));
      const decode = live.active && isNum(live.active_decode_tps) ? fmtRate(live.active_decode_tps) : '—';
      const decodeCell = el('div', 'phase-cell');
      decodeCell.append(rate(measured.generation_tps_ewma));
      if (decode !== '—') decodeCell.append(el('span', 'narrow-live muted', decode + ' live'));
      return [name, rate(measured.prefill_tps_ewma), decodeCell, decode];
    });
    const target = $('inference-rates');
    target.title = phaseRateHelp;
    target.replaceChildren(rows.length
      ? makeTable(['Agent', 'Prefill · tok/s', 'Decode · tok/s', 'Live decode'], rows)
      : el('p', 'empty', 'No agents reporting inference.'));
    const active = telemetry.generation;
    const now = $('inference-now');
    const running = (data.identities || []).filter((identity) => identity.actual_phase === 'running').length;
    const counts = [running ? running + ' running' : 'No agents running'];
    if (active && isNum(active.queued) && active.queued > 0) counts.push(active.queued + ' queued');
    now.textContent = counts.join(' · ');
  }

  function renderInstrumentBar(data) {
    const c = data.counts || {};
    const src = c.sources || {};
    const m = data.metrics || null;
    const mt = m && m.available ? m.totals : null;
    const t = data.telemetry || null;
    const g = t && t.generation;
    const h = t && t.host;
    const mem = t && t.memory;

    // 1. Local generation: sum of each active local agent's own decode speed
    const lg = t && t.local_generation;
    const lgTps = lg && isNum(lg.tps) ? lg.tps : null;
    $('inst-tps').textContent = isNum(lgTps) ? fmtRate(lgTps) : '—';
    $('inst-ewma').textContent = lg && isNum(lg.agents) ? lg.agents + ' active' : '—';
    const qr = g && g.available && (isNum(g.queued) || isNum(g.running)) ? ' · ' + fmtNum(g.queued) + ' queued · ' + fmtNum(g.running) + ' running' : '';
    $('inst-tps-sub').textContent = 'Live decode' + qr;
    if (isNum(lgTps)) {
      tpsHist.push(lgTps);
      if (tpsHist.length > MAX_HIST) tpsHist.shift();
      updateSpark('spark-tps-line', 'spark-tps-area', tpsHist, null);
    }

    // 2. GPU
    $('inst-gpu').textContent = h ? fmtPct(h.gpu_busy_percent) : 'unavailable';
    $('inst-gpu-meta').textContent = h && isNum(h.gpu_clock_mhz) ? Math.round(h.gpu_clock_mhz) + ' MHz' : '—';
    const tempS = h && isNum(h.gpu_temp_c) ? h.gpu_temp_c.toFixed(0) + '°C' : '—';
    const pwrS = h && isNum(h.gpu_power_w) ? h.gpu_power_w.toFixed(0) + 'W' : '—';
    $('inst-gpu-sub').textContent = tempS + ' · ' + pwrS + (h && h.power_sensor_label === 'PPT' ? ' PPT' : '');
    if (h && isNum(h.gpu_busy_percent)) {
      gpuHist.push(h.gpu_busy_percent);
      if (gpuHist.length > MAX_HIST) gpuHist.shift();
      updateSpark('spark-gpu-line', 'spark-gpu-area', gpuHist, 100);
    }

    // 3. Unified memory (RAM + GPU admission headroom; omit swap and BIOS VRAM carveout)
    const hr = mem && isNum(mem.headroom_bytes) ? (mem.headroom_bytes < 0 ? '−' + fmtBytes(-mem.headroom_bytes) : fmtBytes(mem.headroom_bytes)) : 'unavailable';
    $('inst-headroom').textContent = 'GPU headroom ' + hr;
    if (h && isNum(h.ram_used_bytes) && isNum(h.ram_total_bytes) && h.ram_total_bytes > 0) {
      $('inst-ram').textContent = fmtBytes(h.ram_used_bytes) + ' / ' + fmtBytes(h.ram_total_bytes);
      $('bar-ram').style.width = Math.min(100, (h.ram_used_bytes / h.ram_total_bytes) * 100).toFixed(1) + '%';
      $('inst-mem-sub').textContent = 'OS MemAvailable ' + fmtBytes(h.ram_available_bytes);
    } else {
      $('inst-ram').textContent = 'unavailable';
      $('bar-ram').style.width = '0%';
      $('inst-mem-sub').textContent = 'Host memory unavailable';
    }

    // 4. Runtime
    $('inst-reuse').textContent = mt && isNum(mt.cache_reuse_ratio) ? (mt.cache_reuse_ratio * 100).toFixed(1) + '% cache' : 'unavailable';
    $('inst-src').textContent = 'Sources ' + (isNum(src.healthy) ? src.healthy : '—') + '/' + (isNum(src.total) ? src.total : '—');
    const pending = (c.pending_deliveries || 0) + (c.pending_controls || 0);
    $('inst-rt-sub').textContent = (mt ? fmtNum(mt.requests) + ' reqs' : 'Metrics unavailable') + (pending ? ' · ' + pending + ' pending' : '');
  }

  function renderCards(data) {
    cardsEl.replaceChildren();
    const identities = data.identities || [];
    const instCounts = (data.telemetry && data.telemetry.instances) || {};
    const instMetrics = (data.metrics && data.metrics.instances) || {};
    const runningN = identities.filter((i) => i.actual_phase === 'running').length;
    $('agents-sub').textContent = runningN ? runningN + ' running · ' + identities.length + ' total' : identities.length + ' idle';
    if (!identities.length) {
      cardsEl.append(el('div', 'empty', 'No persistent identities registered.'));
      return;
    }

    for (const item of identities) {
      const actual = item.actual_phase || 'unknown';
      const desired = item.desired_phase || 'unknown';
      const ic = instCounts[item.instance] || item.input_counts || null;
      const im = instMetrics[item.instance] || null;
      const isLive = Boolean((ic && ic.active) || actual === 'running');
      const tone = item.exhausted ? 'is-exhausted' : actual === 'running' ? 'is-running' : actual === 'paused' ? 'is-paused' : (actual === 'stopped' || actual === 'failed') ? 'is-stopped' : '';

      const card = el('article', 'agent ' + tone);

      // Header: Name + Status Pill
      const head = el('div', 'ag-head');
      const nameEl = el('div', 'ag-name', item.name || item.id);
      const pills = el('div', 'ag-pills');
      const pPill = el('span', 'pill ' + phaseClass(actual));
      pPill.append(el('span', 'dot' + (isLive ? ' pulse' : '')), document.createTextNode(actual));
      pills.append(pPill);
      if (desired !== actual && !(desired === 'active' && (actual === 'idle' || actual === 'running'))) {
        pills.append(el('span', 'pill ' + phaseClass(desired), '→ ' + desired));
      }
      if (item.exhausted) pills.append(el('span', 'pill danger', 'exhausted'));
      head.append(nameEl, pills);
      card.append(head);

      // Primary readout: prominent when running, calm single box when idle
      if (isLive) {
        const liveBox = el('div', 'ag-live');
        liveBox.append(
          el('div', 'ag-live-ctx', fmtInstCtx(ic, im))
        );
        card.append(liveBox);
      } else {
        const quietBox = el('div', 'ag-quiet');
        const right = el('div', 'muted', fmtInstCtx(ic, im));
        quietBox.append(right);
        card.append(quietBox);
      }

      // Concise operational footer: backend + clickable ephemera count + any nonzero queue/failures
      const c = item.counts || {};
      const foot = el('div', 'ag-foot');
      const fl = el('div', 'ag-foot-left');
      fl.append(el('span', 'mono', (item.backend || 'none')));
      if (ic && ic.queued > 0) fl.append(el('span', 'pill warn', ic.queued + ' queued'));
      if (ic && ic.failed > 0) fl.append(el('span', 'pill danger', ic.failed + ' failed'));
      if ((c.pending_deliveries || 0) > 0) fl.append(el('span', 'pill warn', c.pending_deliveries + ' pending'));

      const ephN = isNum(c.children) ? c.children : 0;
      const ephLink = el('button', 'xs ghost link-chip', ephN + (ephN === 1 ? ' job' : ' jobs'));
      ephLink.title = 'Filter ephemera by ' + item.id;
      ephLink.addEventListener('click', () => {
        ephTab = 'jobs';
        ephQuery = item.id;
        ephSearch.value = item.id;
        ephClear.hidden = false;
        syncTabButtons();
        if (lastData) renderEphemera(lastData);
        ephemeraEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      });
      foot.append(fl, ephLink);
      card.append(foot);

      // Collapsible secondary details (station, grants, request counts, rev, compaction)
      const grants = item.station_grants || {};
      const mcp = (grants.mcp_servers && grants.mcp_servers.length) ? grants.mcp_servers.join(', ') : 'none';
      const det = el('details', 'ag-details');
      if (openDetails.has(item.id)) det.open = true;
      det.addEventListener('toggle', () => {
        if (det.open) openDetails.add(item.id);
        else openDetails.delete(item.id);
      });
      det.append(el('summary', '', 'Agent details'));
      const dg = el('div', 'ag-det-grid');
      dg.append(
        el('div', '', 'Station ' + (item.station || '—')),
        el('div', '', 'locality: ' + (item.locality || 'unknown')),
        el('div', '', fmtRequestCounts(ic)),
        el('div', '', 'compaction: ' + (item.compaction ? 'on' : 'off')),
        el('div', '', 'rev: ' + (isNum(item.runtime_revision) ? item.runtime_revision : '—')),
        el('div', '', 'MCP: ' + mcp)
      );
      det.append(dg);
      card.append(det);

      // Actions
      if (canControl) {
        const actions = el('div', 'ag-actions');
        const busy = inflightIds.has(item.id);
        const viewBtn = el('button', 'primary xs', 'Open console');
        viewBtn.type = 'button';
        viewBtn.addEventListener('click', () => openViewer({ identity: item.id }));
        actions.append(viewBtn);

        const msgBtn = el('button', 'xs', 'Message');
        msgBtn.type = 'button';
        msgBtn.addEventListener('click', () => openMessageModal(item.id));
        actions.append(msgBtn);

        actions.append(el('span', 'sp'));

        for (const [act, label] of [['pause', 'Pause'], ['resume', 'Resume'], ['stop', 'Stop']]) {
          const btn = el('button', 'xs ghost', busy ? '…' : label);
          btn.type = 'button';
          btn.disabled = busy;
          btn.addEventListener('click', () => sendAction(item.id, act));
          actions.append(btn);
        }
        card.append(actions);
      }
      cardsEl.append(card);
    }
  }

  function renderOpsPanel(data) {
    schedView.replaceChildren();
    rtDetails.replaceChildren();
    modelFootprints.replaceChildren();

    const t = data.telemetry || null;
    const g = t && t.generation;
    const h = t && t.host;
    const mem = t && t.memory;
    const s = t && t.scheduler;
    const m = data.metrics || null;
    const mt = m && m.available ? m.totals : null;

    if (s && s.available) {
      schedView.textContent = 'Batch: chunk=' + fmtNum(s.chunk_tokens) + ' · prefill=' + fmtNum(s.read_chunk_tokens) + ' · slice=' + (isNum(s.slice_seconds) ? s.slice_seconds + 's' : 'unavailable');
    } else {
      schedView.textContent = 'Scheduler batch: unavailable';
    }

    const canEdit = canControl && Boolean(s && s.available && s.can_control === true);
    schedForm.hidden = !canEdit;
    btnDiscover.hidden = !canControl;
    if (canEdit && !schedDirty && !schedBusy && document.activeElement !== inChunk && document.activeElement !== inSlice && document.activeElement !== inRead) {
      if (isNum(s.chunk_tokens)) inChunk.value = String(s.chunk_tokens);
      if (isNum(s.slice_seconds)) inSlice.value = String(s.slice_seconds);
      if (isNum(s.read_chunk_tokens)) inRead.value = String(s.read_chunk_tokens);
    }

    const addKv = (k, v, title) => {
      const box = el('div', 'kv-item');
      box.append(el('span', '', k), el('b', '', v));
      if (title) box.title = title;
      rtDetails.append(box);
    };
    const tok = (mt && mt.tokens && mt.tokens.total) || {};
    addKv('Runtime EWMA', g && g.available ? fmtRate(g.live_ewma_tps) : 'unavailable', 'Runtime native-chunk EWMA');
    addKv('Avg Latency', mt && isNum(mt.wall_seconds_avg) ? mt.wall_seconds_avg.toFixed(2) + 's (first ' + (isNum(mt.first_output_seconds_avg) ? mt.first_output_seconds_avg.toFixed(2) + 's' : '—') + ')' : 'unavailable');
    addKv('Runtime Tokens', isNum(tok.total_tokens) ? fmtCompact(tok.total_tokens) + ' (' + fmtCompact(tok.cached_tokens) + ' cached)' : 'unavailable', isNum(tok.total_tokens) ? tok.total_tokens.toLocaleString() + ' total' : '');

    if (mem && mem.models && mem.models.length) {
      modelFootprints.append(el('div', 'note', 'Configured model weights (unified memory estimate; not added to OS RAM):'));
      modelFootprints.append(makeTable(['Model', 'Weights', 'Reclaimable'], mem.models.map((mod) => [
        el('span', 'mono', mod.id),
        fmtBytes(mod.weights_bytes),
        typeof mod.weights_reclaimable === 'boolean' ? (mod.weights_reclaimable ? 'yes' : 'no') : 'unavailable'
      ])));
    }
  }

  function isLivePhase(p) { return p === 'running' || p === 'queued' || p === 'idle' || p === 'interrupted' || p === 'active'; }
  function phaseRank(p) {
    return p === 'running' ? 0 : p === 'queued' ? 1 : p === 'interrupted' ? 2 : p === 'idle' ? 3 : p === 'paused' ? 4 : p === 'complete' ? 5 : p === 'stopped' ? 6 : 7;
  }

  function syncTabButtons() {
    for (const btn of $('eph-tabs').querySelectorAll('.tab')) {
      btn.classList.toggle('active', btn.dataset.tab === ephTab);
    }
  }

  function renderEphemera(data) {
    ephemeraEl.replaceChildren();
    const rawItems = (data.children && data.children.items) || [];
    const inst = (data.telemetry && data.telemetry.instances) || {};
    const instMetrics = (data.metrics && data.metrics.instances) || {};

    const activeList = rawItems.filter((c) => isLivePhase(c.actual_phase));
    const jobsList = rawItems.filter((c) => c.parent !== '__interactive__');
    const interactiveList = rawItems.filter((c) => c.parent === '__interactive__');

    $('cnt-active').textContent = activeList.length;
    $('cnt-jobs').textContent = jobsList.length;
    $('cnt-interactive').textContent = interactiveList.length;
    $('cnt-all').textContent = rawItems.length;

    let list = ephTab === 'active' ? activeList : ephTab === 'jobs' ? jobsList : ephTab === 'interactive' ? interactiveList : rawItems;
    const q = ephQuery.trim().toLowerCase();
    if (q) {
      list = list.filter((c) =>
        (c.id || '').toLowerCase().includes(q) ||
        (c.name || '').toLowerCase().includes(q) ||
        (c.title || '').toLowerCase().includes(q) ||
        (c.parent || '').toLowerCase().includes(q) ||
        (c.backend || '').toLowerCase().includes(q) ||
        (c.station || '').toLowerCase().includes(q) ||
        (c.actual_phase || '').toLowerCase().includes(q)
      );
    }

    list = [...list].sort((a, b) => {
      const ra = phaseRank(a.actual_phase), rb = phaseRank(b.actual_phase);
      if (ra !== rb) return ra - rb;
      return (b.created_at || 0) - (a.created_at || 0);
    });

    if (!list.length) {
      ephemeraEl.append(el('div', 'empty', q ? 'No ephemera match "' + ephQuery + '".' : (ephTab === 'active' ? 'No active ephemera right now.' : 'No ephemera tracked.')));
      return;
    }

    const limit = ephShowAll ? list.length : 12;
    const visible = list.slice(0, limit);
    const headers = ['ID', 'Parent', 'State', 'Backend', 'Requests', 'Speed', 'Age'];
    if (canControl) headers.push('');

    const rows = visible.map((c) => {
      const ic = inst[c.id] || c.input_counts || null;
      const im = instMetrics[c.id] || null;
      const actual = c.actual_phase || 'unknown';
      const stateBadge = el('span', 'pill ' + phaseClass(actual));
      if (actual === 'running') stateBadge.append(el('span', 'dot pulse'));
      stateBadge.append(document.createTextNode(actual));

      const parentLabel = c.parent === '__interactive__' ? 'interactive' : (c.parent === '__standalone__' ? 'standalone' : (c.parent || 'none'));
      const speedCell = el('span', 'mono', fmtInstSpeed(ic, im));
      speedCell.title = phaseRateHelp;

      const idCell = el('div', '');
      if (c.name || c.title) {
        const labelTxt = c.name && c.title ? (c.name + ' — ' + c.title) : (c.name || c.title);
        idCell.append(el('div', '', labelTxt));
        const subId = makeCopyId(c.id);
        subId.classList.add('muted');
        idCell.append(subId);
      } else {
        idCell.append(makeCopyId(c.id));
      }

      const row = [
        idCell,
        el('span', 'mono', parentLabel),
        stateBadge,
        el('span', 'mono', c.backend || 'none'),
        el('span', 'mono muted', fmtRequestCounts(ic)),
        speedCell,
        el('span', 'mono muted', fmtAge(c.created_at, data.generated_at))
      ];
      if (canControl) {
        if (c.parent !== '__interactive__' && actual !== 'deleted') {
          const vBtn = el('button', 'xs', 'View');
          vBtn.type = 'button';
          vBtn.addEventListener('click', () => openViewer({ job: c.id }));
          row.push(vBtn);
        } else {
          row.push(el('span', 'muted', '—'));
        }
      }
      return row;
    });

    ephemeraEl.append(makeTable(headers, rows));

    if (list.length > 12) {
      const foot = el('div', 'tbl-foot');
      foot.append(el('span', '', 'Showing ' + visible.length + ' of ' + list.length));
      const toggleBtn = el('button', 'xs ghost', ephShowAll ? 'Show fewer' : 'Show all (' + list.length + ')');
      toggleBtn.type = 'button';
      toggleBtn.addEventListener('click', () => { ephShowAll = !ephShowAll; if (lastData) renderEphemera(lastData); });
      foot.append(toggleBtn);
      ephemeraEl.append(foot);
    }
  }

  function renderSchedules(schedules, nowSec) {
    schedulesEl.replaceChildren();
    const list = schedules || [];
    const enabled = list.filter((s) => s.enabled);
    $('schedules-sub').textContent = enabled.length + ' enabled / ' + list.length;
    if (!list.length) {
      schedulesEl.append(el('div', 'empty', 'No schedules registered.'));
      return;
    }
    const sorted = [...list].sort((a, b) => {
      if (Boolean(a.enabled) !== Boolean(b.enabled)) return a.enabled ? -1 : 1;
      return (isNum(a.next_due) ? a.next_due : Infinity) - (isNum(b.next_due) ? b.next_due : Infinity);
    });
    const visible = schedShowAll ? sorted : sorted.slice(0, 6);
    for (const s of visible) {
      const row = el('div', 'sched-row');
      const main = el('div', 'sched-main');
      const nm = el('div', 'sched-name', (s.id || '').replace(/^schedule\\./, ''));
      nm.title = s.id;
      const meta = el('div', 'sched-meta', (s.cron || s.kind || 'timer') + (s.timezone ? ' · ' + s.timezone : ''));
      main.append(nm, meta);

      const due = el('div', 'sched-due');
      if (s.enabled) {
        const eta = el('div', 'sched-eta', fmtEta(s.next_due, nowSec));
        eta.title = fmtDateTime(s.next_due);
        due.append(eta);
      } else {
        due.append(el('span', 'pill warn', 'disabled'));
      }
      row.append(main, due);
      schedulesEl.append(row);
    }
    if (sorted.length > 6) {
      const foot = el('div', 'tbl-foot');
      foot.append(el('span', '', visible.length + ' of ' + sorted.length));
      const btn = el('button', 'xs ghost', schedShowAll ? 'Show fewer' : 'Show all (' + sorted.length + ')');
      btn.type = 'button';
      btn.addEventListener('click', () => { schedShowAll = !schedShowAll; if (lastData) renderSchedules(lastData.schedules || [], lastData.generated_at); });
      foot.append(btn);
      schedulesEl.append(foot);
    }
  }

  function eventTone(type) {
    if (!type) return '';
    if (type.includes('complete') || type.includes('resumed') || type.includes('delivered')) return 'ok';
    if (type.includes('running') || type.includes('accepted') || type.includes('message')) return 'rose';
    if (type.includes('interrupted') || type.includes('paused') || type.includes('cancelled')) return 'warn';
    if (type.includes('failed') || type.includes('died') || type.includes('exhausted') || type.includes('stopped')) return 'danger';
    return '';
  }

  function renderLifecycle(lifecycle, nowSec) {
    lifecycleEl.replaceChildren();
    const recent = (lifecycle && lifecycle.recent) || [];
    $('lifecycle-sub').textContent = recent.length + ' recent';
    if (!recent.length) {
      lifecycleEl.append(el('div', 'empty', 'No recent events.'));
      return;
    }
    const list = el('div', 'log-list');
    for (const ev of recent.slice(0, 15)) {
      const row = el('div', 'log-row');
      const left = el('div', 'log-left');
      const t = el('span', 'log-time', fmtTime(ev.at));
      t.title = fmtAge(ev.at, nowSec) + ' ago';
      left.append(t, el('span', 'pill ' + eventTone(ev.type), (ev.type || 'unknown').replace(/^execution\\./, '')));
      row.append(left, makeCopyId(ev.id || 'unknown'));
      list.append(row);
    }
    lifecycleEl.append(list);
  }

  function renderAll(data) {
    roPill.hidden = canControl;
    globalControls.hidden = !canControl;
    renderInference(data);
    renderInstrumentBar(data);
    renderCards(data);
    renderEphemera(data);
    renderOpsPanel(data);
    renderSchedules(data.schedules || [], data.generated_at);
    renderLifecycle(data.lifecycle || null, data.generated_at);
  }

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
    const defOpt = el('option', '', 'Default for agent');
    defOpt.value = '';
    bSel.append(defOpt);
    for (const b of ((lastData && lastData.backends) || [])) {
      const opt = el('option', '', b);
      opt.value = b;
      bSel.append(opt);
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
      if (!res.ok) { showToast('Viewer failed (' + res.status + ')', true); return; }
      showToast('Opened TUI for ' + (payload.identity || shortId(payload.job)));
    } catch (err) {
      showToast('Viewer error: ' + err.message, true);
    }
  }

  async function sendAction(identityId, action) {
    if (!canControl || inflightIds.has(identityId)) return;
    const reqId = crypto.randomUUID();
    inflightIds.add(identityId);
    showToast('Sending ' + action + ' → ' + identityId + '…');
    if (lastData) renderCards(lastData);
    try {
      const res = await fetch('/dashboard/control/' + encodeURIComponent(identityId) + '/' + action, {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: reqId })
      });
      if (res.status === 401) {
        canControl = false;
        showToast('Unauthorized (401). Switched to read-only.', true);
        if (lastData) renderAll(lastData);
        return;
      }
      if (!res.ok) { showToast('Action ' + action + ' failed (' + res.status + ')', true); return; }
      showToast('Accepted ' + action + ' for ' + identityId);
      await refresh();
    } catch (err) {
      showToast('Action error: ' + err.message, true);
    } finally {
      inflightIds.delete(identityId);
      if (lastData) renderCards(lastData);
    }
  }

  async function sendBulk(endpoint, label) {
    if (!canControl) return;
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
    const ct = Number(inChunk.value), ss = Number(inSlice.value), rt = Number(inRead.value);
    if (!Number.isInteger(rt) || rt <= 0) { schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Prefill must be a positive integer.'; return; }
    if (!Number.isInteger(ct) || ct <= 0) { schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Chunk must be a positive integer.'; return; }
    if (!Number.isFinite(ss) || ss <= 0) { schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Slice must be a positive number.'; return; }
    schedBusy = true; schedSubmit.disabled = true;
    schedMsg.className = 'sched-msg'; schedMsg.textContent = 'Updating…';
    try {
      const res = await fetch('/dashboard/scheduler', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chunk_tokens: ct, read_chunk_tokens: rt, slice_seconds: ss })
      });
      if (res.status === 401) { canControl = false; schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Unauthorized (401).'; if (lastData) renderAll(lastData); return; }
      if (!res.ok) { schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Update failed (' + res.status + ').'; return; }
      const updated = await res.json();
      schedDirty = false;
      if (updated && isNum(updated.chunk_tokens)) inChunk.value = String(updated.chunk_tokens);
      if (updated && isNum(updated.slice_seconds)) inSlice.value = String(updated.slice_seconds);
      if (updated && isNum(updated.read_chunk_tokens)) inRead.value = String(updated.read_chunk_tokens);
      schedMsg.className = 'sched-msg ok';
      schedMsg.textContent = 'Saved.';
      showToast('Scheduler updated');
      await refresh();
    } catch (err) {
      schedMsg.className = 'sched-msg err'; schedMsg.textContent = 'Error: ' + err.message;
    } finally {
      schedBusy = false; schedSubmit.disabled = false;
    }
  }

  async function refresh() {
    if (inFlight || pollPaused) return;
    inFlight = true;
    try {
      const res = await fetch('/dashboard/data', { cache: 'no-store' });
      if (res.status === 401) { canControl = false; setConn('err', 'Unauthorized (401)'); return; }
      if (!res.ok) { setConn('err', 'Stale (' + res.status + ') · retrying…'); return; }
      const data = await res.json();
      canControl=Boolean(data.can_control);
      lastData = data;
      lastOkMs = Date.now();
      renderAll(data);
      setConn('ok', 'Live');
      updatedAt.textContent = new Date(lastOkMs).toLocaleTimeString();
    } catch (err) {
      setConn('err', 'Offline · retrying…');
    } finally {
      inFlight = false;
    }
  }

  inChunk.addEventListener('input', () => { schedDirty = true; });
  inSlice.addEventListener('input', () => { schedDirty = true; });
  inRead.addEventListener('input', () => { schedDirty = true; });
  schedForm.addEventListener('submit', submitScheduler);

  liveBtn.addEventListener('click', () => {
    pollPaused = !pollPaused;
    if (pollPaused) setConn('warn', 'Paused');
    else refresh();
  });
  retryBtn.addEventListener('click', () => { pollPaused = false; refresh(); });

  $('eph-tabs').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.tab');
    if (!btn) return;
    ephTab = btn.dataset.tab;
    ephShowAll = false;
    syncTabButtons();
    if (lastData) renderEphemera(lastData);
  });
  ephSearch.addEventListener('input', () => {
    ephQuery = ephSearch.value;
    ephClear.hidden = !ephQuery;
    ephShowAll = false;
    if (lastData) renderEphemera(lastData);
  });
  ephClear.addEventListener('click', () => {
    ephQuery = ''; ephSearch.value = ''; ephClear.hidden = true;
    if (lastData) renderEphemera(lastData);
  });

  $('btn-msg-open').addEventListener('click', () => openMessageModal());
  $('btn-spawn-open').addEventListener('click', () => openSpawnModal());
  $('btn-pause-all').addEventListener('click', () => sendBulk('pause-all', 'Pause all'));
  $('btn-resume-all').addEventListener('click', () => sendBulk('resume-all', 'Resume all'));
  btnDiscover.addEventListener('click', async () => {
    btnDiscover.disabled = true;
    try {
      const res = await fetch('/dashboard/discover-models', { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      showToast(res.ok ? 'Models refreshed' : 'Discover failed (' + res.status + ')', !res.ok);
      if (res.ok) await refresh();
    } catch (err) { showToast('Discover error: ' + err.message, true); }
    finally { btnDiscover.disabled = false; }
  });

  for (const btn of document.querySelectorAll('[data-close]')) {
    btn.addEventListener('click', () => $(btn.dataset.close).close());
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
      dlgSpawn.close(); showToast('Spawned job on ' + identity); await refresh();
    } catch (err) { showToast('Spawn error: ' + err.message, true); }
  });

  function startPoll() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, 3000);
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
