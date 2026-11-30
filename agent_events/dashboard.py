"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
import json
import math
import time

from . import storage as dbs, telemetry

_TERMINAL_CONTROLS = {'applied', 'completed', 'done', 'cancelled'}
_TERMINAL_JOB_PHASES = {'complete', 'failed', 'deleted', 'cancelled', 'stopped'}
_TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens')
_METRIC_KEYS = ('requests', 'completed', 'failed', 'uncertain', 'queued',
                'wall_seconds_avg', 'first_output_seconds_avg', 'cache_reuse_ratio',
                'native_decode_tps_avg')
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


async def _execution_view(service, runtime, subject, execution_id, backends):
    if subject.get('_driver') == 'external':
        return _project_execution(subject, {}, backends)
    cached = subject.get('_cached_status')
    if cached is not None and subject.get('state') in _TERMINAL_JOB_PHASES:
        return _project_execution(subject, cached, backends)
    status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    return _project_execution(subject, status, backends)


async def snapshot(service, runtime):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    with contextlib.closing(dbs.connect(service['root'])) as db:
        identities = dbs.objects(db, 'identities')
        stations = {station['id']: station for station in dbs.objects(db, 'stations')}
        jobs = []
        for row in db.execute(
            "SELECT id, json_extract(body, '$.parent') AS parent, json_extract(body, '$.station') AS station, "
            "json_extract(body, '$.created_at') AS created_at, json_extract(body, '$.state') AS state, "
            "json_extract(body, '$.backend') AS backend, json_extract(body, '$.driver') AS driver, "
            "json_extract(body, '$.result.status') AS cached_status "
            "FROM objects WHERE kind='ephemera'"
        ):
            cached = json.loads(row['cached_status']) if isinstance(row['cached_status'], str) else None
            jobs.append({
                'id': row['id'], 'parent': row['parent'], 'station': row['station'],
                'created_at': row['created_at'], 'state': row['state'], 'backend': row['backend'],
                '_driver': row['driver'],
                '_cached_status': cached if isinstance(cached, dict) else None,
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
    observations = await asyncio.gather(*(_execution_view(service, runtime, subject, ident, backends)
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
        child = {'id': job['id'], 'parent': job.get('parent'), 'station': job.get('station'),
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
<title>CointOS · Operator Dashboard</title>
<style>
:root{
  color-scheme:light;
  --bg:#faf6f3;
  --bg-accent:#f5ece7;
  --surface:#ffffff;
  --surface-subtle:#fcf9f7;
  --ink:#1d1a20;
  --ink-soft:#564e54;
  --ink-muted:#7d7278;
  --border:#e6dad5;
  --border-strong:#d4c2bc;
  --rose:#d94868;
  --rose-deep:#a92e4b;
  --rose-soft:#fdf0f3;
  --rose-border:#f1c5cf;
  --obsidian:#1c1920;
  --obsidian-2:#25212a;
  --obsidian-3:#2f2a36;
  --obsidian-border:#383240;
  --obsidian-ink:#fcf6f2;
  --obsidian-soft:#b9aeb5;
  --obsidian-muted:#8a7f87;
  --ok:#1f7a4c;
  --ok-bg:#ebf7f0;
  --ok-border:#b7e1c8;
  --ok-dark:#5ee09b;
  --warn:#b36b00;
  --warn-bg:#fef6e7;
  --warn-border:#f1d39b;
  --warn-dark:#fbbf24;
  --danger:#c62843;
  --danger-bg:#fdecef;
  --danger-border:#f4bcc6;
  --danger-dark:#ff7a90;
  --radius:12px;
  --radius-sm:8px;
  --radius-xs:6px;
  --shadow-sm:0 1px 2px rgba(29,26,32,.05),0 1px 1px rgba(29,26,32,.03);
  --shadow:0 4px 14px rgba(29,26,32,.06),0 1px 3px rgba(29,26,32,.04);
  --shadow-dark:0 10px 26px rgba(28,25,32,.18),0 2px 6px rgba(28,25,32,.1);
  --font-sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --font-mono:ui-monospace,"SFMono-Regular","JetBrains Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box;}
[hidden] { display: none !important; }
html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font:14px/1.45 var(--font-sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;}
body{
  background:
    radial-gradient(900px 420px at 92% -6%, rgba(217,72,104,.10), transparent 60%),
    radial-gradient(640px 360px at 8% -10%, rgba(217,72,104,.06), transparent 60%),
    var(--bg);
  min-height:100vh;
}

/* Topbar */
.topbar{
  position:sticky;top:0;z-index:30;
  background:rgba(250,246,243,.86);
  backdrop-filter:blur(12px);
  border-bottom:1px solid var(--border);
}
.topbar-inner{
  max-width:1680px;margin:0 auto;padding:12px 24px;
  display:flex;align-items:center;justify-content:space-between;gap:12px 20px;flex-wrap:wrap;
}
.brand{display:flex;align-items:center;gap:11px;}
.brand-mark{
  width:30px;height:30px;border-radius:9px;
  background:linear-gradient(135deg,var(--obsidian) 0%,#34232d 100%);
  display:grid;place-items:center;box-shadow:0 2px 8px rgba(217,72,104,.24);
  flex-shrink:0;
}
.brand-mark span{
  width:11px;height:11px;border-radius:50%;
  background:var(--rose);box-shadow:0 0 0 3px rgba(217,72,104,.28);
}
.brand-title{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;}
h1{margin:0;font-size:21px;line-height:1;letter-spacing:-.04em;font-weight:850;color:var(--ink);}
h1 em{font-style:normal;color:var(--rose);}
.brand-tag{
  font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;
  color:var(--ink-muted);padding-left:8px;border-left:1px solid var(--border-strong);
}
.topbar-right{display:flex;align-items:center;gap:8px;flex-wrap:wrap;}
.conn-chip{
  display:inline-flex;align-items:center;gap:7px;
  padding:5px 11px;border-radius:999px;font-size:12px;font-weight:650;
  background:var(--surface);border:1px solid var(--border);color:var(--ink-soft);
}
.conn-chip.ok{background:var(--ok-bg);border-color:var(--ok-border);color:var(--ok);}
.conn-chip.warn{background:var(--warn-bg);border-color:var(--warn-border);color:var(--warn);}
.conn-chip.danger{background:var(--danger-bg);border-color:var(--danger-border);color:var(--danger);}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block;flex-shrink:0;}
.dot.pulse{animation:pulse 1.8s ease-in-out infinite;}
@keyframes pulse{0%,100%{opacity:1;transform:scale(1);}50%{opacity:.42;transform:scale(.82);}}
.updated-at{font-size:12px;color:var(--ink-muted);font-family:var(--font-mono);}

/* Buttons */
button{
  appearance:none;border:1px solid var(--border-strong);background:var(--surface);color:var(--ink);
  border-radius:var(--radius-sm);padding:6px 12px;font:650 12px/1.25 var(--font-sans);
  cursor:pointer;display:inline-flex;align-items:center;gap:6px;
  transition:background .12s,border-color .12s,color .12s,transform .08s,box-shadow .12s;
  box-shadow:var(--shadow-sm);white-space:nowrap;
}
button:hover:not(:disabled){border-color:var(--rose);color:var(--rose-deep);background:var(--rose-soft);}
button:active:not(:disabled){transform:translateY(1px);}
button:disabled{opacity:.48;cursor:not-allowed;}
button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{
  outline:2px solid var(--rose);outline-offset:2px;
}
button.primary{background:var(--obsidian);color:var(--obsidian-ink);border-color:var(--obsidian);}
button.primary:hover:not(:disabled){background:var(--rose-deep);border-color:var(--rose-deep);color:#fff;}
button.rose{background:var(--rose);color:#fff;border-color:var(--rose);}
button.rose:hover:not(:disabled){background:var(--rose-deep);border-color:var(--rose-deep);color:#fff;}
button.ghost{background:transparent;border-color:transparent;box-shadow:none;color:var(--ink-soft);}
button.ghost:hover:not(:disabled){background:var(--bg-accent);color:var(--ink);border-color:transparent;}
button.sm{padding:4px 9px;font-size:11.5px;border-radius:var(--radius-xs);}

/* Layout */
main{max-width:1680px;margin:0 auto;padding:20px 24px 56px;}
.sec-head{
  display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;
  margin:24px 0 12px;
}
.sec-head:first-child{margin-top:0;}
.sec-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;}
h2{margin:0;font-size:16px;font-weight:800;letter-spacing:-.025em;color:var(--ink);}
.sec-sub{font-size:12px;color:var(--ink-muted);font-weight:500;}

/* Banner / Toast */
.alert-bar{
  margin-bottom:16px;padding:10px 14px;border-radius:var(--radius-sm);
  background:var(--danger-bg);border:1px solid var(--danger-border);color:var(--danger);
  font-size:12.5px;font-weight:600;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
}
.toast{
  position:fixed;right:22px;bottom:22px;z-index:60;
  background:var(--obsidian);color:var(--obsidian-ink);
  border:1px solid var(--obsidian-border);border-radius:var(--radius-sm);
  padding:10px 14px;font-size:12.5px;font-weight:600;
  box-shadow:var(--shadow-dark);max-width:420px;
  opacity:0;transform:translateY(8px);pointer-events:none;
  transition:opacity .18s,transform .18s;
}
.toast.show{opacity:1;transform:translateY(0);}
.toast.err{background:#471420;border-color:var(--rose);}

/* Summary KPI Strip */
.kpi-grid{
  display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;
}
@media (max-width:1260px){.kpi-grid{grid-template-columns:repeat(3,minmax(0,1fr));}}
@media (max-width:720px){.kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr));}}
@media (max-width:460px){.kpi-grid{grid-template-columns:1fr;}}
.kpi{
  background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
  padding:14px 16px;box-shadow:var(--shadow-sm);display:flex;flex-direction:column;gap:4px;min-width:0;
}
.kpi.dark{
  background:linear-gradient(160deg,var(--obsidian) 0%,#26202a 100%);
  border-color:var(--obsidian-border);color:var(--obsidian-ink);box-shadow:var(--shadow-dark);
}
.kpi-top{display:flex;align-items:center;justify-content:space-between;gap:8px;}
.kpi-label{font-size:11px;font-weight:750;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-muted);}
.kpi.dark .kpi-label{color:var(--obsidian-soft);}
.kpi-val{font-size:24px;font-weight:850;letter-spacing:-.04em;line-height:1.15;overflow-wrap:anywhere;}
.kpi-sub{font-size:12px;color:var(--ink-soft);line-height:1.35;overflow-wrap:anywhere;}
.kpi.dark .kpi-sub{color:var(--obsidian-soft);}
.spark-wrap{margin-top:6px;height:30px;width:100%;}
.spark{width:100%;height:100%;display:block;overflow:visible;}
.spark-area{fill:rgba(217,72,104,.18);}
.spark-line{fill:none;stroke:var(--rose);stroke-width:2;stroke-linecap:round;stroke-linejoin:round;}
.spark.green .spark-area{fill:rgba(94,224,155,.16);}
.spark.green .spark-line{stroke:var(--ok-dark);}

/* Persistent Agent Cards */
.agents-grid{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:14px;
}
article.agent-card{
  background:var(--obsidian);color:var(--obsidian-ink);
  border:1px solid var(--obsidian-border);border-radius:var(--radius);
  padding:16px 18px 14px;box-shadow:var(--shadow-dark);
  display:flex;flex-direction:column;gap:12px;position:relative;overflow:hidden;
  transition:border-color .15s,transform .15s;
}
article.agent-card::before{
  content:'';position:absolute;top:0;left:0;right:0;height:3px;background:var(--obsidian-border);
}
article.agent-card.st-running::before{background:linear-gradient(90deg,var(--rose),var(--ok-dark));}
article.agent-card.st-idle::before{background:var(--ok-dark);}
article.agent-card.st-paused::before{background:var(--warn-dark);}
article.agent-card.st-stopped::before,article.agent-card.st-danger::before{background:var(--danger-dark);}
article.agent-card:hover{border-color:#544a5e;}

.agent-head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;}
.agent-id-group{min-width:0;}
.agent-name{font-size:18px;font-weight:800;letter-spacing:-.03em;line-height:1.2;color:#fff;overflow-wrap:anywhere;}
.agent-id{
  display:inline-block;margin-top:3px;font:500 11.5px/1.2 var(--font-mono);color:var(--obsidian-muted);
  cursor:pointer;border-radius:4px;padding:1px 4px;margin-left:-4px;
}
.agent-id:hover{color:var(--obsidian-ink);background:var(--obsidian-3);}

.status-pills{display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end;}
.pill{
  display:inline-flex;align-items:center;gap:5px;
  padding:3px 9px;border-radius:999px;font-size:11px;font-weight:750;
  letter-spacing:.03em;text-transform:uppercase;white-space:nowrap;
  border:1px solid var(--border-strong);background:var(--bg-accent);color:var(--ink-soft);
}
.pill.ok{background:var(--ok-bg);border-color:var(--ok-border);color:var(--ok);}
.pill.warn{background:var(--warn-bg);border-color:var(--warn-border);color:var(--warn);}
.pill.danger{background:var(--danger-bg);border-color:var(--danger-border);color:var(--danger);}
.pill.rose{background:var(--rose-soft);border-color:var(--rose-border);color:var(--rose-deep);}

.agent-card .pill{background:var(--obsidian-2);border-color:var(--obsidian-border);color:var(--obsidian-soft);}
.agent-card .pill.ok{background:rgba(94,224,155,.12);border-color:rgba(94,224,155,.35);color:var(--ok-dark);}
.agent-card .pill.running{background:rgba(217,72,104,.18);border-color:rgba(217,72,104,.48);color:#ff94aa;}
.agent-card .pill.warn{background:rgba(251,191,36,.12);border-color:rgba(251,191,36,.35);color:var(--warn-dark);}
.agent-card .pill.danger{background:rgba(255,122,144,.14);border-color:rgba(255,122,144,.4);color:var(--danger-dark);}

.agent-telemetry{
  background:var(--obsidian-2);border:1px solid var(--obsidian-border);border-radius:var(--radius-sm);
  padding:10px 12px;display:flex;flex-direction:column;gap:6px;
}
.agent-telemetry.live{border-color:rgba(217,72,104,.42);background:linear-gradient(135deg,rgba(217,72,104,.10),var(--obsidian-2) 60%);}
.t-row{display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12px;}
.t-k{color:var(--obsidian-muted);font-weight:700;font-size:11px;text-transform:uppercase;letter-spacing:.05em;}
.t-v{color:var(--obsidian-ink);font-family:var(--font-mono);font-size:12px;overflow-wrap:anywhere;}
.t-v.highlight{color:#ff9fb3;font-weight:700;}
.cache-track{height:4px;border-radius:999px;background:var(--obsidian-3);overflow:hidden;margin-top:2px;}
.cache-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,var(--rose),var(--ok-dark));transition:width .3s ease;}

.exec-strip{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;}
.exec-box{
  background:var(--obsidian-2);border:1px solid var(--obsidian-border);border-radius:var(--radius-xs);
  padding:6px 4px;text-align:center;
}
.exec-box span{display:block;font-size:10px;text-transform:uppercase;letter-spacing:.05em;color:var(--obsidian-muted);font-weight:700;}
.exec-box b{display:block;font-size:15px;font-weight:800;color:var(--obsidian-ink);margin-top:1px;}
.exec-box.hot{border-color:rgba(217,72,104,.45);background:rgba(217,72,104,.12);}
.exec-box.hot b{color:#ff94aa;}
.exec-box.err{border-color:rgba(255,122,144,.45);}
.exec-box.err b{color:var(--danger-dark);}

.agent-chips{display:flex;flex-wrap:wrap;gap:6px;font-size:11.5px;color:var(--obsidian-soft);}
.chip{
  display:inline-flex;align-items:center;gap:5px;
  padding:3px 8px;border-radius:var(--radius-xs);
  background:var(--obsidian-2);border:1px solid var(--obsidian-border);
  max-width:100%;overflow-wrap:anywhere;
}
.chip b{color:var(--obsidian-ink);font-weight:650;}
.chip.link{cursor:pointer;}
.chip.link:hover{border-color:var(--rose);color:#fff;}

.agent-actions{
  display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding-top:10px;
  border-top:1px solid var(--obsidian-border);align-items:center;
}
.agent-actions button{
  background:var(--obsidian-2);color:var(--obsidian-ink);border-color:var(--obsidian-border);
  box-shadow:none;padding:5px 10px;font-size:11.5px;
}
.agent-actions button:hover:not(:disabled){background:var(--obsidian-3);border-color:var(--rose);color:#fff;}
.agent-actions button.act-view{background:rgba(217,72,104,.16);border-color:rgba(217,72,104,.42);color:#ffb3c3;}
.agent-actions button.act-view:hover:not(:disabled){background:var(--rose);border-color:var(--rose);color:#fff;}
.agent-actions button.act-warn:hover:not(:disabled){border-color:var(--warn-dark);color:var(--warn-dark);}
.agent-actions button.act-danger:hover:not(:disabled){border-color:var(--danger-dark);color:var(--danger-dark);}
.agent-actions .spacer{flex:1;}

/* Cards & Panels */
.two-col{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:16px;}
.panel{
  background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);
  padding:16px 18px;box-shadow:var(--shadow-sm);min-width:0;
}

/* Gauges */
.gauge-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;}
.gauge{
  background:var(--surface-subtle);border:1px solid var(--border);border-radius:var(--radius-sm);
  padding:10px 12px;display:flex;flex-direction:column;gap:3px;min-width:0;
}
.gauge-head{display:flex;align-items:baseline;justify-content:space-between;gap:6px;}
.gauge-k{font-size:10.5px;font-weight:750;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-muted);}
.gauge-pct{font-size:11px;font-weight:750;color:var(--ink-soft);font-family:var(--font-mono);}
.gauge-v{font-size:18px;font-weight:800;letter-spacing:-.03em;color:var(--ink);overflow-wrap:anywhere;}
.gauge-s{font-size:11.5px;color:var(--ink-soft);line-height:1.3;overflow-wrap:anywhere;}
.bar{height:6px;border-radius:999px;background:var(--bg-accent);overflow:hidden;margin-top:5px;}
.bar i{display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,var(--rose),#eb6d87);max-width:100%;transition:width .25s ease;}
.bar i.high{background:linear-gradient(90deg,var(--danger),#e0485e);}
.bar i.ok{background:linear-gradient(90deg,#2fa366,#47be7e);}

.note{font-size:11.5px;color:var(--ink-muted);margin:10px 0 6px;line-height:1.4;}

/* Scheduler form */
.sched-box{
  margin-top:14px;padding-top:14px;border-top:1px solid var(--border);
}
.sched-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;}
.sched-summary{font-size:12.5px;color:var(--ink-soft);}
.sched-summary strong{color:var(--ink);}
.sched-form{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin-top:8px;}
.sched-form label{
  display:flex;flex-direction:column;gap:4px;
  font-size:11px;font-weight:750;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted);
}
input[type="number"],input[type="text"],input[type="search"],select,textarea{
  background:var(--surface);color:var(--ink);border:1px solid var(--border-strong);
  border-radius:var(--radius-xs);padding:6px 10px;font:550 13px/1.3 var(--font-sans);
}
input[type="number"]{width:118px;font-family:var(--font-mono);}
.sched-msg{font-size:12px;font-weight:650;margin-top:8px;min-height:16px;}
.sched-msg.err{color:var(--danger);}
.sched-msg.ok{color:var(--ok);}

/* Ephemera toolbar & tables */
.toolbar{
  display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
  margin-bottom:12px;
}
.tabs{display:inline-flex;background:var(--bg-accent);padding:3px;border-radius:var(--radius-sm);border:1px solid var(--border);gap:2px;flex-wrap:wrap;}
.tab{
  border:none;background:transparent;box-shadow:none;color:var(--ink-soft);
  padding:5px 10px;border-radius:var(--radius-xs);font-size:12px;font-weight:650;
}
.tab:hover:not(:disabled){background:rgba(255,255,255,.6);color:var(--ink);border:none;}
.tab.active{background:var(--surface);color:var(--ink);box-shadow:var(--shadow-sm);}
.tab .cnt{
  font-size:11px;font-family:var(--font-mono);color:var(--ink-muted);
  background:var(--bg-accent);padding:1px 6px;border-radius:999px;
}
.tab.active .cnt{background:var(--rose-soft);color:var(--rose-deep);}
.search-wrap{display:flex;align-items:center;gap:8px;flex-wrap:wrap;}
.search-input{width:230px;max-width:100%;}

.tbl-wrap{overflow-x:auto;}
table{width:100%;border-collapse:collapse;font-size:12.5px;}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--border);vertical-align:middle;}
th{
  font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--ink-muted);
  font-weight:750;background:var(--surface-subtle);white-space:nowrap;
  border-bottom:1px solid var(--border-strong);
}
tbody tr:hover{background:var(--surface-subtle);}
tbody tr:last-child td{border-bottom:none;}
.mono{font-family:var(--font-mono);font-size:12px;}
.copy-id{
  font-family:var(--font-mono);font-size:11.5px;color:var(--ink);
  background:var(--bg-accent);padding:2px 6px;border-radius:4px;cursor:pointer;
  display:inline-block;white-space:nowrap;border:1px solid transparent;
}
.copy-id:hover{border-color:var(--rose-border);background:var(--rose-soft);color:var(--rose-deep);}
.cell-muted{color:var(--ink-muted);}
.tbl-footer{
  display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
  margin-top:10px;padding-top:10px;border-top:1px solid var(--border);font-size:12px;color:var(--ink-muted);
}

.empty{
  padding:22px;border-radius:var(--radius-sm);border:1px dashed var(--border-strong);
  color:var(--ink-muted);text-align:center;font-size:13px;background:var(--surface-subtle);
}

/* Dialog modals */
dialog{
  border:1px solid var(--border-strong);border-radius:var(--radius);
  padding:0;width:min(520px,calc(100vw - 32px));background:var(--surface);color:var(--ink);
  box-shadow:0 24px 60px rgba(28,25,32,.28);
}
dialog::backdrop{background:rgba(28,25,32,.48);backdrop-filter:blur(3px);}
.dlg-head{
  padding:14px 18px;border-bottom:1px solid var(--border);
  display:flex;align-items:center;justify-content:space-between;gap:10px;
}
.dlg-head h3{margin:0;font-size:15px;font-weight:800;letter-spacing:-.02em;}
.dlg-body{padding:16px 18px;display:flex;flex-direction:column;gap:12px;}
.field{display:flex;flex-direction:column;gap:5px;}
.field label{font-size:11.5px;font-weight:750;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-muted);}
.field textarea{min-height:104px;resize:vertical;font-family:var(--font-sans);}
.dlg-foot{
  padding:12px 18px;border-top:1px solid var(--border);background:var(--surface-subtle);
  display:flex;justify-content:flex-end;gap:8px;
}

@media (max-width:720px){
  .topbar-inner,main{padding-left:14px;padding-right:14px;}
  .search-input{width:100%;}
  input[type="number"]{width:100%;}
  .sched-form label{flex:1 1 120px;}
}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-inner">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true"><span></span></div>
      <div class="brand-title">
        <h1>Coint<em>OS</em></h1>
        <span class="brand-tag">Operator Dashboard</span>
      </div>
    </div>
    <div class="topbar-right">
      <span id="conn-chip" class="conn-chip warn"><span id="conn-dot" class="dot pulse"></span><span id="conn-status">Connecting…</span></span>
      <span id="updated-at" class="updated-at"></span>
      <span id="mode-pill" class="pill">Read-only</span>
      <button id="poll-btn" type="button" class="sm">Pause refresh</button>
      <button id="retry-btn" type="button" class="sm rose" hidden>Retry now</button>
      <span id="global-controls" class="topbar-right" hidden>
        <button id="btn-msg-open" type="button" class="sm primary">Message</button>
        <button id="btn-spawn-open" type="button" class="sm">Spawn job</button>
        <button id="btn-pause-all" type="button" class="sm">Pause all</button>
        <button id="btn-resume-all" type="button" class="sm">Resume all</button>
      </span>
    </div>
  </div>
</header>

<main>
  <div id="stale-banner" class="alert-bar" hidden>
    <span id="stale-text"></span>
    <button id="stale-retry" type="button" class="sm">Retry now</button>
  </div>

  <section class="kpi-grid" aria-label="Overview metrics">
    <div class="kpi dark">
      <div class="kpi-top"><span class="kpi-label">Live Decode Speed</span><span id="kpi-ewma-chip" class="pill" style="background:rgba(255,255,255,.08);border-color:rgba(255,255,255,.15);color:#e6dce0;">EWMA —</span></div>
      <div id="kpi-speed" class="kpi-val">unavailable</div>
      <div id="kpi-speed-sub" class="kpi-sub">Last completed native chunk</div>
      <div class="spark-wrap">
        <svg class="spark" viewBox="0 0 120 30" preserveAspectRatio="none" aria-hidden="true">
          <path id="spark-tps-area" class="spark-area" d=""></path>
          <path id="spark-tps-line" class="spark-line" d=""></path>
        </svg>
      </div>
    </div>
    <div class="kpi dark">
      <div class="kpi-top"><span class="kpi-label">GPU Utilization</span><span id="kpi-gpu-meta" class="mono" style="font-size:11px;color:#cfc3bf;">—</span></div>
      <div id="kpi-gpu" class="kpi-val">unavailable</div>
      <div id="kpi-gpu-sub" class="kpi-sub">Thermal &amp; power telemetry</div>
      <div class="spark-wrap">
        <svg class="spark green" viewBox="0 0 120 30" preserveAspectRatio="none" aria-hidden="true">
          <path id="spark-gpu-area" class="spark-area" d=""></path>
          <path id="spark-gpu-line" class="spark-line" d=""></path>
        </svg>
      </div>
    </div>
    <div class="kpi">
      <div class="kpi-top"><span class="kpi-label">Active Work</span><span id="kpi-gen-q" class="pill">Queue —</span></div>
      <div id="kpi-work" class="kpi-val">unavailable</div>
      <div id="kpi-work-sub" class="kpi-sub">Identities &amp; ephemera</div>
    </div>
    <div class="kpi">
      <div class="kpi-top"><span class="kpi-label">Memory Headroom</span><span id="kpi-vram-chip" class="mono cell-muted" style="font-size:11px;">VRAM —</span></div>
      <div id="kpi-mem" class="kpi-val">unavailable</div>
      <div id="kpi-mem-sub" class="kpi-sub">Runtime admission headroom</div>
    </div>
    <div class="kpi">
      <div class="kpi-top"><span class="kpi-label">Runtime Throughput</span><span id="kpi-reuse-chip" class="pill ok">Reuse —</span></div>
      <div id="kpi-req" class="kpi-val">unavailable</div>
      <div id="kpi-req-sub" class="kpi-sub">Requests &amp; completed decode</div>
    </div>
    <div class="kpi">
      <div class="kpi-top"><span class="kpi-label">Event Pipeline</span><span id="kpi-src-chip" class="pill">Sources —</span></div>
      <div id="kpi-pipe" class="kpi-val">unavailable</div>
      <div id="kpi-pipe-sub" class="kpi-sub">Pending deliveries &amp; controls</div>
    </div>
  </section>

  <div class="sec-head">
    <div class="sec-title"><h2>Persistent Agents</h2><span id="agents-sub" class="sec-sub"></span></div>
  </div>
  <section id="cards" class="agents-grid"></section>

  <div class="two-col" style="margin-top:24px;">
    <section>
      <div class="sec-head" style="margin-top:0;">
        <div class="sec-title"><h2>Host &amp; GPU Telemetry</h2><span id="host-sub" class="sec-sub"></span></div>
      </div>
      <div id="host-box" class="panel"></div>
    </section>
    <section>
      <div class="sec-head" style="margin-top:0;">
        <div class="sec-title"><h2>Generation &amp; Scheduler</h2><span id="gen-sub" class="sec-sub"></span></div>
        <button id="btn-discover" type="button" class="sm" hidden>Discover models</button>
      </div>
      <div class="panel">
        <div id="gen-box"></div>
        <div class="sched-box">
          <div class="sched-head">
            <div id="sched-view" class="sched-summary"></div>
          </div>
          <form id="sched-form" class="sched-form" hidden>
            <label>Chunk tokens<input id="in-chunk" type="number" min="1" step="1" required></label>
            <label>Prefill batch<input id="in-read" type="number" min="1" step="1" required></label>
            <label>Slice seconds<input id="in-slice" type="number" min="0.01" step="any" required></label>
            <button id="sched-submit" type="submit" class="primary">Apply batch</button>
          </form>
          <div id="sched-msg" class="sched-msg"></div>
        </div>
      </div>
    </section>
  </div>

  <div class="sec-head">
    <div class="sec-title"><h2>Ephemera &amp; Sessions</h2><span id="ephemera-sub" class="sec-sub"></span></div>
  </div>
  <section class="panel">
    <div class="toolbar">
      <div id="eph-tabs" class="tabs" role="tablist">
        <button type="button" class="tab active" data-tab="active">Active <span id="cnt-active" class="cnt">0</span></button>
        <button type="button" class="tab" data-tab="jobs">Agent Jobs <span id="cnt-jobs" class="cnt">0</span></button>
        <button type="button" class="tab" data-tab="interactive">Interactive <span id="cnt-interactive" class="cnt">0</span></button>
        <button type="button" class="tab" data-tab="all">All <span id="cnt-all" class="cnt">0</span></button>
      </div>
      <div class="search-wrap">
        <input id="eph-search" class="search-input" type="search" placeholder="Filter by ID, parent, backend, station…">
        <button id="eph-clear" type="button" class="sm ghost" hidden>Clear</button>
      </div>
    </div>
    <div id="ephemera"></div>
  </section>

  <div class="two-col" style="margin-top:24px;">
    <section>
      <div class="sec-head" style="margin-top:0;">
        <div class="sec-title"><h2>Schedules</h2><span id="schedules-sub" class="sec-sub"></span></div>
      </div>
      <div id="schedules" class="panel"></div>
    </section>
    <section>
      <div class="sec-head" style="margin-top:0;">
        <div class="sec-title"><h2>Recent Lifecycle</h2><span id="lifecycle-sub" class="sec-sub"></span></div>
      </div>
      <div id="lifecycle" class="panel"></div>
    </section>
  </div>
</main>

<dialog id="dlg-message">
  <form id="form-message">
    <div class="dlg-head"><h3>Send Message to Agent</h3><button type="button" class="sm ghost" data-close="dlg-message">Close</button></div>
    <div class="dlg-body">
      <div class="field">
        <label for="msg-to">Recipient Identity</label>
        <select id="msg-to" required></select>
      </div>
      <div class="field">
        <label for="msg-text">Message</label>
        <textarea id="msg-text" placeholder="Type message to enqueue for this agent…" required></textarea>
      </div>
    </div>
    <div class="dlg-foot">
      <button type="button" data-close="dlg-message">Cancel</button>
      <button type="submit" class="rose">Send message</button>
    </div>
  </form>
</dialog>

<dialog id="dlg-spawn">
  <form id="form-spawn">
    <div class="dlg-head"><h3>Spawn Ephemeral Job</h3><button type="button" class="sm ghost" data-close="dlg-spawn">Close</button></div>
    <div class="dlg-body">
      <div class="field">
        <label for="spawn-id">Parent Identity</label>
        <select id="spawn-id" required></select>
      </div>
      <div class="field">
        <label for="spawn-backend">Backend (optional)</label>
        <select id="spawn-backend"><option value="">Default for identity</option></select>
      </div>
      <div class="field">
        <label for="spawn-text">Task Prompt</label>
        <textarea id="spawn-text" placeholder="Describe the one-shot job for the ephemeral agent…" required></textarea>
      </div>
    </div>
    <div class="dlg-foot">
      <button type="button" data-close="dlg-spawn">Cancel</button>
      <button type="submit" class="rose">Spawn job</button>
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
  let toastTimer = null;
  const inflightIds = new Set();
  const tpsHistory = [];
  const gpuHistory = [];
  const MAX_HIST = 45;

  const $ = (id) => document.getElementById(id);
  const connChip = $('conn-chip');
  const connDot = $('conn-dot');
  const connStatus = $('conn-status');
  const modePill = $('mode-pill');
  const pollBtn = $('poll-btn');
  const retryBtn = $('retry-btn');
  const updatedAt = $('updated-at');
  const globalControls = $('global-controls');
  const staleBanner = $('stale-banner');
  const staleText = $('stale-text');
  const cardsEl = $('cards');
  const hostBox = $('host-box');
  const genBox = $('gen-box');
  const schedView = $('sched-view');
  const schedForm = $('sched-form');
  const inChunk = $('in-chunk');
  const inSlice = $('in-slice');
  const inRead = $('in-read');
  const schedSubmit = $('sched-submit');
  const schedMsg = $('sched-msg');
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
    toastTimer = setTimeout(() => { toastEl.className = 'toast'; }, 3600);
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
    if (id.length <= 18) return id;
    return id.slice(0, 12) + '…' + id.slice(-4);
  }
  function makeCopyId(id) {
    const span = el('span', 'copy-id', shortId(id));
    span.title = id + ' (click to copy)';
    span.addEventListener('click', () => copyText(id, shortId(id)));
    return span;
  }

  function fmtInstSpeed(ic, im) {
    if (ic && ic.active) {
      if (isNum(ic.active_decode_tps)) {
        return 'active ' + fmtRate(ic.active_decode_tps) + (isNum(ic.native_chunk_tps) ? ' · last chunk ' + fmtRate(ic.native_chunk_tps) : '');
      }
      if (isNum(ic.native_chunk_tps)) return 'active chunk ' + fmtRate(ic.native_chunk_tps);
      if (isNum(ic.reading) && ic.reading > 0) return 'active prefill';
      return 'active · unavailable';
    }
    if (im && isNum(im.native_decode_tps_avg)) return 'completed average ' + fmtRate(im.native_decode_tps_avg);
    if (ic && isNum(ic.native_chunk_tps)) return 'last chunk ' + fmtRate(ic.native_chunk_tps);
    return 'unavailable';
  }
  function fmtInstCtx(ic, im) {
    if (ic && ic.active) {
      const parts = [];
      if (isNum(ic.prompt_tokens)) parts.push('prompt ' + fmtCompact(ic.prompt_tokens));
      if (isNum(ic.generated_tokens)) parts.push('gen ' + fmtCompact(ic.generated_tokens));
      if (isNum(ic.cache_tokens)) parts.push('cache ' + fmtCompact(ic.cache_tokens));
      if (isNum(ic.kept_tokens)) parts.push('kept ' + fmtCompact(ic.kept_tokens));
      return parts.length ? 'active: ' + parts.join(' · ') : 'active: unavailable';
    }
    const latest = im && im.tokens && im.tokens.latest;
    if (latest && (isNum(latest.prompt_tokens) || isNum(latest.completion_tokens) || isNum(latest.cached_tokens))) {
      const parts = [];
      if (isNum(latest.prompt_tokens)) parts.push('prompt ' + fmtCompact(latest.prompt_tokens));
      if (isNum(latest.completion_tokens)) parts.push('out ' + fmtCompact(latest.completion_tokens));
      if (isNum(latest.cached_tokens)) parts.push('cache ' + fmtCompact(latest.cached_tokens));
      if (im && isNum(im.cache_reuse_ratio)) parts.push('reuse ' + fmtPct(im.cache_reuse_ratio * 100));
      return 'last completed: ' + parts.join(' · ');
    }
    if (ic && (isNum(ic.last_prefill_tokens) || isNum(ic.last_cache_tokens) || isNum(ic.last_kept_tokens))) {
      const parts = [];
      if (isNum(ic.last_prefill_tokens)) parts.push('prefill ' + fmtCompact(ic.last_prefill_tokens));
      if (isNum(ic.last_cache_tokens)) parts.push('cache ' + fmtCompact(ic.last_cache_tokens));
      if (isNum(ic.last_kept_tokens)) parts.push('kept ' + fmtCompact(ic.last_kept_tokens));
      return 'last chunk: ' + parts.join(' · ');
    }
    return 'unavailable';
  }
  function instCachePct(ic, im) {
    if (ic && ic.active && isNum(ic.cache_tokens) && isNum(ic.prompt_tokens) && ic.prompt_tokens > 0) {
      return Math.min(100, (ic.cache_tokens / ic.prompt_tokens) * 100);
    }
    if (im && isNum(im.cache_reuse_ratio)) return Math.min(100, im.cache_reuse_ratio * 100);
    return null;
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
    if (!line || !area) return;
    if (!arr.length) { line.setAttribute('d', ''); area.setAttribute('d', ''); return; }
    const series = arr.length === 1 ? [arr[0], arr[0]] : arr;
    const w = 120, h = 28, pad = 3;
    const hi = maxCap || Math.max(1, ...series) * 1.15;
    const pts = series.map((v, i) => {
      const x = (i / (series.length - 1)) * w;
      const y = h - pad - (Math.max(0, Math.min(hi, v)) / hi) * (h - pad * 2);
      return [x.toFixed(1), y.toFixed(1)];
    });
    const dLine = 'M' + pts.map((p) => p[0] + ',' + p[1]).join(' L');
    const dArea = dLine + ' L' + w + ',' + h + ' L0,' + h + ' Z';
    line.setAttribute('d', dLine);
    area.setAttribute('d', dArea);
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

  function makeGauge(label, valueText, subText, pct, barTone) {
    const box = el('div', 'gauge');
    const head = el('div', 'gauge-head');
    head.append(el('span', 'gauge-k', label));
    if (isNum(pct)) head.append(el('span', 'gauge-pct', pct.toFixed(0) + '%'));
    box.append(head, el('div', 'gauge-v', valueText));
    if (subText) box.append(el('div', 'gauge-s', subText));
    if (isNum(pct)) {
      const clamped = Math.max(0, Math.min(100, pct));
      const bar = el('div', 'bar');
      const fill = el('i', barTone || (clamped >= 85 ? 'high' : ''));
      fill.style.width = clamped.toFixed(1) + '%';
      bar.append(fill);
      box.append(bar);
    }
    return box;
  }

  function setConn(state, text) {
    connChip.className = 'conn-chip ' + (state === 'ok' ? 'ok' : state === 'err' ? 'danger' : 'warn');
    connDot.className = 'dot' + (state === 'ok' && !pollPaused ? ' pulse' : '');
    connStatus.textContent = text;
    retryBtn.hidden = state === 'ok';
    if (state === 'err') {
      staleBanner.hidden = false;
      staleText.textContent = text;
    } else {
      staleBanner.hidden = true;
    }
  }

  function renderSummary(data) {
    const c = data.counts || {};
    const src = c.sources || {};
    const m = data.metrics || null;
    const t = data.telemetry || null;
    const g = t && t.generation;
    const h = t && t.host;
    const mem = t && t.memory;
    const byPhase = (data.children && data.children.by_phase) || {};
    const activeEph = (byPhase.running || 0) + (byPhase.queued || 0) + (byPhase.idle || 0) + (byPhase.interrupted || 0);

    // Live Decode Speed KPI + sparkline
    $('kpi-speed').textContent = g && g.available ? fmtRate(g.native_chunk_tps) : 'unavailable';
    $('kpi-ewma-chip').textContent = 'EWMA ' + (g && g.available && isNum(g.live_ewma_tps) ? g.live_ewma_tps.toFixed(1) : '—');
    $('kpi-speed-sub').textContent = ((g && g.native_chunk_label) || 'Last completed native chunk') + ' · ' + ((g && g.live_ewma_label) || 'Runtime native-chunk EWMA');
    if (g && g.available && isNum(g.native_chunk_tps)) {
      tpsHistory.push(g.native_chunk_tps);
      if (tpsHistory.length > MAX_HIST) tpsHistory.shift();
      updateSpark('spark-tps-line', 'spark-tps-area', tpsHistory, null);
    }

    // GPU KPI + sparkline
    $('kpi-gpu').textContent = h ? fmtPct(h.gpu_busy_percent) : 'unavailable';
    $('kpi-gpu-meta').textContent = h && isNum(h.gpu_temp_c) ? h.gpu_temp_c.toFixed(0) + '°C · ' + (isNum(h.gpu_power_w) ? h.gpu_power_w.toFixed(0) + 'W' : '—') : '—';
    $('kpi-gpu-sub').textContent = h && isNum(h.gpu_clock_mhz) ? 'Clock ' + Math.round(h.gpu_clock_mhz) + ' MHz · ' + (h.power_sensor_label === 'PPT' ? 'APU PPT' : 'Power') : 'Host/GPU telemetry';
    if (h && isNum(h.gpu_busy_percent)) {
      gpuHistory.push(h.gpu_busy_percent);
      if (gpuHistory.length > MAX_HIST) gpuHistory.shift();
      updateSpark('spark-gpu-line', 'spark-gpu-area', gpuHistory, 100);
    }

    // Active Work KPI
    const idCnt = isNum(c.identities) ? c.identities : 'unavailable';
    $('kpi-work').textContent = idCnt + ' agents · ' + activeEph + ' live';
    $('kpi-gen-q').textContent = g && g.available && (isNum(g.queued) || isNum(g.running)) ? 'Gen ' + fmtNum(g.queued) + 'Q / ' + fmtNum(g.running) + 'R' : 'Gen —';
    $('kpi-gen-q').className = 'pill ' + (g && g.available && g.running > 0 ? 'rose' : '');
    $('kpi-work-sub').textContent = (isNum(c.children) ? c.children : 'unavailable') + ' tracked ephemera · ' + (g && g.available ? 'prompt ' + fmtCompact(g.prompt_tokens) + ' · gen ' + fmtCompact(g.generated_tokens) : 'generation idle');

    // Memory Headroom KPI
    const headroomStr = mem && isNum(mem.headroom_bytes) ? (mem.headroom_bytes < 0 ? '−' + fmtBytes(-mem.headroom_bytes) : fmtBytes(mem.headroom_bytes)) : 'unavailable';
    $('kpi-mem').textContent = headroomStr;
    $('kpi-vram-chip').textContent = h && isNum(h.vram_used_bytes) ? 'VRAM ' + fmtBytes(h.vram_used_bytes) + ' / ' + fmtBytes(h.vram_total_bytes) : 'VRAM —';
    $('kpi-mem-sub').textContent = 'GPU admission headroom' + (h && isNum(h.ram_used_bytes) ? ' · RAM ' + fmtBytes(h.ram_used_bytes) + '/' + fmtBytes(h.ram_total_bytes) : '');

    // Runtime Throughput KPI
    const mt = m && m.available ? m.totals : null;
    $('kpi-req').textContent = mt ? fmtNum(mt.requests) + ' reqs' : 'unavailable';
    $('kpi-reuse-chip').textContent = mt && isNum(mt.cache_reuse_ratio) ? 'Reuse ' + (mt.cache_reuse_ratio * 100).toFixed(1) + '%' : 'Reuse —';
    $('kpi-req-sub').textContent = mt ? 'Failed ' + fmtNum(mt.failed) + ' · Completed avg ' + fmtRate(mt.native_decode_tps_avg) : 'Runtime metrics unavailable';

    // Event Pipeline KPI
    const delN = isNum(c.pending_deliveries) ? c.pending_deliveries : '—';
    const ctrlN = isNum(c.pending_controls) ? c.pending_controls : '—';
    $('kpi-pipe').textContent = delN + ' del · ' + ctrlN + ' ctrl';
    const srcOk = isNum(src.healthy) && isNum(src.total) && src.unhealthy === 0;
    $('kpi-src-chip').textContent = 'Sources ' + (isNum(src.healthy) ? src.healthy : '—') + '/' + (isNum(src.total) ? src.total : '—');
    $('kpi-src-chip').className = 'pill ' + (srcOk ? 'ok' : (src.unhealthy > 0 ? 'danger' : ''));
    $('kpi-pipe-sub').textContent = (isNum(c.schedules) ? c.schedules : '—') + ' schedules · ' + (src.unhealthy ? src.unhealthy + ' unhealthy sources' : 'all sources healthy');
  }

  function renderCards(data) {
    cardsEl.replaceChildren();
    const identities = data.identities || [];
    const instCounts = (data.telemetry && data.telemetry.instances) || {};
    const instMetrics = (data.metrics && data.metrics.instances) || {};
    $('agents-sub').textContent = identities.length + ' registered';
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
      const cardTone = item.exhausted ? 'st-danger' : actual === 'running' ? 'st-running' : actual === 'paused' ? 'st-paused' : (actual === 'stopped' || actual === 'failed') ? 'st-stopped' : 'st-idle';

      const card = el('article', 'agent-card ' + cardTone);

      // Header
      const head = el('div', 'agent-head');
      const idGroup = el('div', 'agent-id-group');
      idGroup.append(el('div', 'agent-name', item.name || item.id));
      const idChip = el('span', 'agent-id', item.id + (isNum(item.runtime_revision) ? ' · rev ' + item.runtime_revision : ''));
      idChip.title = 'Click to copy instance ID: ' + item.instance;
      idChip.addEventListener('click', () => copyText(item.instance, item.id));
      idGroup.append(idChip);

      const pills = el('div', 'status-pills');
      const phasePill = el('span', 'pill ' + phaseClass(actual));
      phasePill.append(el('span', 'dot' + (isLive ? ' pulse' : '')), document.createTextNode(actual));
      pills.append(phasePill);
      if (desired !== actual && !(desired === 'active' && (actual === 'idle' || actual === 'running'))) {
        pills.append(el('span', 'pill ' + phaseClass(desired), 'desired: ' + desired));
      }
      if (item.exhausted) pills.append(el('span', 'pill danger', 'exhausted'));
      head.append(idGroup, pills);
      card.append(head);

      // Telemetry band
      const tel = el('div', 'agent-telemetry' + (isLive ? ' live' : ''));
      const rSpeed = el('div', 't-row');
      rSpeed.append(el('span', 't-k', 'Speed'), el('span', 't-v' + (isLive ? ' highlight' : ''), fmtInstSpeed(ic, im)));
      const rCtx = el('div', 't-row');
      rCtx.append(el('span', 't-k', 'Context/Cache:'), el('span', 't-v', fmtInstCtx(ic, im)));
      tel.append(rSpeed, rCtx);
      const cachePct = instCachePct(ic, im);
      if (isNum(cachePct)) {
        const track = el('div', 'cache-track');
        track.title = 'Cache reuse: ' + cachePct.toFixed(1) + '%';
        const fill = el('div', 'cache-fill');
        fill.style.width = cachePct.toFixed(1) + '%';
        track.append(fill);
        tel.append(track);
      }
      card.append(tel);

      // 4-up Execution Strip
      const strip = el('div', 'exec-strip');
      for (const [k, lbl] of [['queued', 'Queued'], ['running', 'Running'], ['completed', 'Done'], ['failed', 'Failed']]) {
        const val = ic && isNum(ic[k]) ? ic[k] : null;
        const cls = (k === 'running' && val > 0) || (k === 'queued' && val > 0) ? 'exec-box hot' : (k === 'failed' && val > 0) ? 'exec-box err' : 'exec-box';
        const b = el('div', cls);
        b.append(el('span', '', lbl), el('b', '', val !== null ? fmtCompact(val) : '—'));
        strip.append(b);
      }
      card.append(strip);

      // Metadata Chips
      const grants = item.station_grants || {};
      const mcp = (grants.mcp_servers && grants.mcp_servers.length) ? grants.mcp_servers.join(', ') : null;
      const c = item.counts || {};
      const chips = el('div', 'agent-chips');

      const cBack = el('span', 'chip');
      cBack.append(el('b', '', item.backend || 'none'), document.createTextNode(' (' + (item.locality || 'unknown') + ')'));
      chips.append(cBack);

      const cSta = el('span', 'chip');
      cSta.append(document.createTextNode('station: '), el('b', '', item.station || 'none'));
      if (grants.directory) cSta.title = grants.directory;
      chips.append(cSta);

      if (mcp) {
        const cMcp = el('span', 'chip');
        cMcp.append(document.createTextNode('MCP: '), el('b', '', mcp));
        chips.append(cMcp);
      }

      const cComp = el('span', 'chip', 'compaction: ' + (item.compaction ? 'on' : 'off'));
      chips.append(cComp);

      const ephCount = isNum(c.children) ? c.children : 0;
      const cEph = el('span', 'chip link', ephCount + ' ephemera');
      cEph.title = 'Filter ephemera table by ' + item.id;
      cEph.addEventListener('click', () => {
        ephTab = 'jobs';
        ephQuery = item.id;
        ephSearch.value = item.id;
        ephClear.hidden = false;
        syncTabButtons();
        if (lastData) renderEphemera(lastData);
        ephemeraEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      });
      chips.append(cEph);

      if ((c.pending_deliveries || 0) > 0 || (c.pending_controls || 0) > 0) {
        chips.append(el('span', 'chip', 'pending: ' + (c.pending_deliveries || 0) + ' del / ' + (c.pending_controls || 0) + ' ctrl'));
      }
      card.append(chips);

      // Actions
      if (canControl) {
        const actions = el('div', 'agent-actions');
        const busy = inflightIds.has(item.id);
        const viewBtn = el('button', 'act-view', 'View TUI');
        viewBtn.type = 'button';
        viewBtn.addEventListener('click', () => openViewer({ identity: item.id }));
        actions.append(viewBtn);

        const msgBtn = el('button', '', 'Message');
        msgBtn.type = 'button';
        msgBtn.addEventListener('click', () => openMessageModal(item.id));
        actions.append(msgBtn);

        actions.append(el('span', 'spacer'));

        for (const [act, cls, label] of [['pause', 'act-warn', 'Pause'], ['resume', '', 'Resume'], ['stop', 'act-danger', 'Stop']]) {
          const btn = el('button', cls, busy ? '…' : label);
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

  function renderHost(telemetry) {
    hostBox.replaceChildren();
    const h = telemetry && telemetry.host;
    $('host-sub').textContent = telemetry && isNum(telemetry.sampled_at) ? 'sampled ' + fmtTime(telemetry.sampled_at) : 'unavailable';
    if (!h) {
      hostBox.append(el('div', 'empty', 'Host & GPU telemetry: unavailable'));
      return;
    }
    const grid = el('div', 'gauge-grid');
    const ramPct = isNum(h.ram_used_bytes) && isNum(h.ram_total_bytes) && h.ram_total_bytes > 0 ? (h.ram_used_bytes / h.ram_total_bytes) * 100 : null;
    const swapPct = isNum(h.swap_used_bytes) && isNum(h.swap_total_bytes) && h.swap_total_bytes > 0 ? (h.swap_used_bytes / h.swap_total_bytes) * 100 : null;
    const vramPct = isNum(h.vram_used_bytes) && isNum(h.vram_total_bytes) && h.vram_total_bytes > 0 ? (h.vram_used_bytes / h.vram_total_bytes) * 100 : null;
    const memory = telemetry.memory || {};
    grid.append(
      makeGauge('Host RAM', isNum(h.ram_used_bytes) ? fmtBytes(h.ram_used_bytes) : 'unavailable', 'of ' + fmtBytes(h.ram_total_bytes) + ' · OS MemAvailable (not GPU headroom): ' + fmtBytes(h.ram_available_bytes), ramPct),
      makeGauge('GPU VRAM', isNum(h.vram_used_bytes) ? fmtBytes(h.vram_used_bytes) : 'unavailable', 'of ' + fmtBytes(h.vram_total_bytes) + ' · excludes shared host/SVM', vramPct),
      makeGauge('Swap', isNum(h.swap_used_bytes) ? fmtBytes(h.swap_used_bytes) : 'unavailable', 'of ' + fmtBytes(h.swap_total_bytes), swapPct, 'ok'),
      makeGauge('GPU Busy', fmtPct(h.gpu_busy_percent), 'utilization', h.gpu_busy_percent),
      makeGauge('GPU Clock', isNum(h.gpu_clock_mhz) ? Math.round(h.gpu_clock_mhz) + ' MHz' : 'unavailable', 'frequency'),
      makeGauge('GPU Temp', isNum(h.gpu_temp_c) ? h.gpu_temp_c.toFixed(1) + ' °C' : 'unavailable', 'thermal sensor'),
      makeGauge(h.power_sensor_label === 'PPT' ? 'APU Package Power' : 'Hardware Power', isNum(h.gpu_power_w) ? h.gpu_power_w.toFixed(1) + ' W' : 'unavailable', 'live draw'),
      makeGauge('Allocatable GPU Headroom', (isNum(memory.headroom_bytes) && memory.headroom_bytes < 0 ? '−' + fmtBytes(-memory.headroom_bytes) : fmtBytes(memory.headroom_bytes)), 'Runtime admission headroom')
    );
    if (isNum(memory.server_used_bytes)) {
      grid.append(makeGauge('Runtime Accounted Memory', fmtBytes(memory.server_used_bytes), 'limit ' + fmtBytes(memory.server_limit_bytes)));
    }
    hostBox.append(grid);
    if (memory.accounting) hostBox.append(el('div', 'note', memory.accounting));
    if (memory.models && memory.models.length) {
      hostBox.append(el('div', 'note', 'Configured model footprint estimates; not asserted resident allocations. Do not add to OS RAM or VRAM.'));
      hostBox.append(makeTable(['Model', 'Footprint', 'Weights', 'Reclaimable'], memory.models.map((model) => [
        el('span', 'mono', model.id),
        fmtBytes(model.memory_bytes),
        fmtBytes(model.weights_bytes),
        typeof model.weights_reclaimable === 'boolean'
          ? el('span', 'pill ' + (model.weights_reclaimable ? 'ok' : ''), model.weights_reclaimable ? 'yes' : 'no')
          : 'unavailable'
      ])));
    }
  }

  function renderGenAndScheduler(data) {
    genBox.replaceChildren();
    schedView.replaceChildren();
    const t = data.telemetry || null;
    const g = t && t.generation;
    const m = data.metrics || null;
    const s = t && t.scheduler;
    $('gen-sub').textContent = (g && g.available) || (m && m.available) ? 'live' : 'unavailable';

    const kv = el('div', 'gauge-grid');
    kv.append(
      makeGauge((g && g.native_chunk_label) || 'Last completed native chunk', g && g.available ? fmtRate(g.native_chunk_tps) : 'unavailable', 'native chunk speed'),
      makeGauge((g && g.live_ewma_label) || 'Runtime native-chunk EWMA', g && g.available ? fmtRate(g.live_ewma_tps) : 'unavailable', 'rolling native-chunk estimate')
    );
    if (m && m.available && m.totals) {
      const mt = m.totals;
      const tok = (mt.tokens && mt.tokens.total) || {};
      const gTok = makeGauge('Runtime Tokens', fmtCompact(tok.total_tokens), 'cached: ' + fmtCompact(tok.cached_tokens) + (isNum(mt.cache_reuse_ratio) ? ' (' + (mt.cache_reuse_ratio * 100).toFixed(1) + '%)' : ''));
      if (isNum(tok.total_tokens)) gTok.title = 'Total: ' + tok.total_tokens.toLocaleString() + ' · Cached: ' + (isNum(tok.cached_tokens) ? tok.cached_tokens.toLocaleString() : 'unavailable');
      kv.append(
        makeGauge('Avg Latency', isNum(mt.wall_seconds_avg) ? mt.wall_seconds_avg.toFixed(2) + 's' : 'unavailable', 'first out: ' + (isNum(mt.first_output_seconds_avg) ? mt.first_output_seconds_avg.toFixed(2) + 's' : 'unavailable')),
        gTok
      );
      if (isNum(mt.native_decode_tps_avg)) {
        kv.append(makeGauge('Completed Decode Avg', fmtRate(mt.native_decode_tps_avg), 'persisted decode average'));
      }
    }
    genBox.append(kv);

    if (s && s.available) {
      schedView.append(
        el('strong', '', 'Scheduler batch: '),
        document.createTextNode('chunk_tokens=' + fmtNum(s.chunk_tokens) + ' · read_chunk_tokens=' + fmtNum(s.read_chunk_tokens) + ' · slice_seconds=' + (isNum(s.slice_seconds) ? s.slice_seconds : 'unavailable'))
      );
    } else {
      schedView.append(el('strong', '', 'Scheduler batch: '), document.createTextNode('unavailable'));
    }

    const canEdit = canControl && Boolean(s && s.available && s.can_control === true);
    schedForm.hidden = !canEdit;
    btnDiscover.hidden = !canControl;
    if (canEdit && !schedDirty && !schedBusy && document.activeElement !== inChunk && document.activeElement !== inSlice && document.activeElement !== inRead) {
      if (isNum(s.chunk_tokens)) inChunk.value = String(s.chunk_tokens);
      if (isNum(s.slice_seconds)) inSlice.value = String(s.slice_seconds);
      if (isNum(s.read_chunk_tokens)) inRead.value = String(s.read_chunk_tokens);
    }
  }

  function isLivePhase(p) {
    return p === 'running' || p === 'queued' || p === 'idle' || p === 'interrupted';
  }
  function phaseRank(p) {
    if (p === 'running') return 0;
    if (p === 'queued') return 1;
    if (p === 'interrupted') return 2;
    if (p === 'idle') return 3;
    if (p === 'paused') return 4;
    if (p === 'complete') return 5;
    if (p === 'stopped') return 6;
    return 7;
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
    $('ephemera-sub').textContent = activeList.length + ' active · ' + rawItems.length + ' total tracked';

    let list = ephTab === 'active' ? activeList : ephTab === 'jobs' ? jobsList : ephTab === 'interactive' ? interactiveList : rawItems;
    const q = ephQuery.trim().toLowerCase();
    if (q) {
      list = list.filter((c) =>
        (c.id || '').toLowerCase().includes(q) ||
        (c.parent || '').toLowerCase().includes(q) ||
        (c.backend || '').toLowerCase().includes(q) ||
        (c.station || '').toLowerCase().includes(q) ||
        (c.actual_phase || '').toLowerCase().includes(q)
      );
    }

    // Sort: live phases first, then newest first
    list = [...list].sort((a, b) => {
      const ra = phaseRank(a.actual_phase), rb = phaseRank(b.actual_phase);
      if (ra !== rb) return ra - rb;
      return (b.created_at || 0) - (a.created_at || 0);
    });

    if (!list.length) {
      const emptyMsg = q ? 'No ephemera match "' + ephQuery + '".' : (ephTab === 'active' ? 'No active ephemera right now.' : 'No ephemera currently tracked.');
      ephemeraEl.append(el('div', 'empty', emptyMsg));
      return;
    }

    const limit = ephShowAll ? list.length : 15;
    const visible = list.slice(0, limit);
    const headers = ['ID', 'Parent', 'State', 'Backend', 'Q/R/C/F', 'Speed', 'Context / Cache', 'Age'];
    if (canControl) headers.push('');

    const rows = visible.map((c) => {
      const ic = inst[c.id] || c.input_counts || null;
      const im = instMetrics[c.id] || null;
      const actual = c.actual_phase || 'unknown';
      const desired = c.desired_phase || 'unknown';
      const stateLabel = desired === actual ? actual : desired + ' → ' + actual;
      const stateBadge = el('span', 'pill ' + phaseClass(actual));
      if (actual === 'running') stateBadge.append(el('span', 'dot pulse'));
      stateBadge.append(document.createTextNode(stateLabel));

      const qrcf = ic ? [ic.queued, ic.running, ic.completed, ic.failed].map((v) => isNum(v) ? v : '—').join('/') : 'unavailable';
      const parentLabel = c.parent === '__interactive__' ? 'interactive' : (c.parent === '__standalone__' ? 'standalone' : (c.parent || 'none'));
      const backendCell = el('div');
      backendCell.append(el('div', 'mono', c.backend || 'none'));
      if (c.station) backendCell.append(el('div', 'cell-muted', c.station + ' · ' + (c.locality || 'unknown')));
      else backendCell.append(el('div', 'cell-muted', c.locality || 'unknown'));

      const row = [
        makeCopyId(c.id),
        el('span', 'mono', parentLabel),
        stateBadge,
        backendCell,
        el('span', 'mono', qrcf),
        el('span', 'mono', fmtInstSpeed(ic, im)),
        el('span', 'mono', fmtInstCtx(ic, im)),
        el('span', 'mono', fmtAge(c.created_at, data.generated_at))
      ];
      if (canControl) {
        if (c.parent !== '__interactive__' && actual !== 'deleted') {
          const vBtn = el('button', 'sm', 'View');
          vBtn.type = 'button';
          vBtn.addEventListener('click', () => openViewer({ job: c.id }));
          row.push(vBtn);
        } else {
          row.push(el('span', 'cell-muted', '—'));
        }
      }
      return row;
    });

    ephemeraEl.append(makeTable(headers, rows));

    if (list.length > 15) {
      const foot = el('div', 'tbl-footer');
      foot.append(el('span', '', 'Showing ' + visible.length + ' of ' + list.length + ' matching items'));
      const toggleBtn = el('button', 'sm', ephShowAll ? 'Show fewer (15)' : 'Show all (' + list.length + ')');
      toggleBtn.type = 'button';
      toggleBtn.addEventListener('click', () => {
        ephShowAll = !ephShowAll;
        if (lastData) renderEphemera(lastData);
      });
      foot.append(toggleBtn);
      ephemeraEl.append(foot);
    }
  }

  function renderSchedules(schedules, nowSec) {
    schedulesEl.replaceChildren();
    const list = schedules || [];
    const enabledCount = list.filter((s) => s.enabled).length;
    $('schedules-sub').textContent = enabledCount + ' enabled · ' + list.length + ' total';
    if (!list.length) {
      schedulesEl.append(el('div', 'empty', 'No schedules registered.'));
      return;
    }
    const sorted = [...list].sort((a, b) => {
      if (Boolean(a.enabled) !== Boolean(b.enabled)) return a.enabled ? -1 : 1;
      const na = isNum(a.next_due) ? a.next_due : Infinity;
      const nb = isNum(b.next_due) ? b.next_due : Infinity;
      return na - nb;
    });
    const rows = sorted.map((s) => {
      const shortName = (s.id || '').replace(/^schedule\\./, '');
      const nameCell = el('div');
      const strong = el('div', 'mono', shortName);
      strong.title = s.id;
      nameCell.append(strong);
      if (s.timezone) nameCell.append(el('div', 'cell-muted', s.timezone));

      const dueCell = el('div');
      dueCell.append(el('div', '', fmtEta(s.next_due, nowSec)));
      if (isNum(s.next_due)) dueCell.append(el('div', 'cell-muted mono', fmtDateTime(s.next_due)));

      const exprEl = el('span', 'mono', s.cron || s.kind || 'unavailable');
      exprEl.style.whiteSpace = 'nowrap';
      return [
        nameCell,
        el('span', 'pill ' + (s.enabled ? 'ok' : 'warn'), s.enabled ? 'enabled' : 'disabled'),
        exprEl,
        dueCell
      ];
    });
    schedulesEl.append(makeTable(['Schedule', 'Status', 'Expression', 'Next Due'], rows));
  }

  function eventTone(type) {
    if (!type) return '';
    if (type.includes('complete') || type.includes('resumed')) return 'ok';
    if (type.includes('running') || type.includes('accepted') || type.includes('message')) return 'rose';
    if (type.includes('interrupted') || type.includes('paused') || type.includes('retry')) return 'warn';
    if (type.includes('failed') || type.includes('died') || type.includes('exhausted') || type.includes('stopped')) return 'danger';
    return '';
  }

  function renderLifecycle(lifecycle, nowSec) {
    lifecycleEl.replaceChildren();
    const recent = (lifecycle && lifecycle.recent) || [];
    $('lifecycle-sub').textContent = recent.length + ' recent events';
    if (!recent.length) {
      lifecycleEl.append(el('div', 'empty', 'No lifecycle events recorded.'));
      return;
    }
    const rows = recent.slice(0, 15).map((ev) => {
      const timeCell = el('div');
      timeCell.append(el('div', 'mono', fmtTime(ev.at)));
      timeCell.append(el('div', 'cell-muted', fmtAge(ev.at, nowSec) + ' ago'));
      return [
        timeCell,
        el('span', 'pill ' + eventTone(ev.type), ev.type || 'unknown'),
        makeCopyId(ev.id || 'unknown')
      ];
    });
    lifecycleEl.append(makeTable(['Time', 'Type', 'Event ID'], rows));
  }

  function renderAll(data) {
    modePill.textContent = canControl ? 'Operator controls' : 'Read-only';
    modePill.className = 'pill ' + (canControl ? 'ok' : '');
    globalControls.hidden = !canControl;
    renderSummary(data);
    renderCards(data);
    renderHost(data.telemetry || null);
    renderGenAndScheduler(data);
    renderEphemera(data);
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
        const opt = el('option', '', (item.name || item.id) + ' (' + item.id + ')');
        opt.value = item.id;
        sel.append(opt);
      }
      if (prev) sel.value = prev;
    }
    const bSel = $('spawn-backend');
    const prevB = bSel.value;
    bSel.replaceChildren();
    bSel.append(el('option', '', 'Default for identity'));
    bSel.firstChild.value = '';
    for (const b of ((lastData && lastData.backends) || [])) {
      const opt = el('option', '', b);
      opt.value = b;
      bSel.append(opt);
    }
    if (prevB) bSel.value = prevB;
  }

  function openMessageModal(identityId) {
    populateSelects(identityId);
    $('msg-text').value = '';
    dlgMsg.showModal();
    $('msg-text').focus();
  }

  function openSpawnModal(identityId) {
    populateSelects(identityId);
    $('spawn-text').value = '';
    dlgSpawn.showModal();
    $('spawn-text').focus();
  }

  async function openViewer(payload) {
    try {
      const res = await fetch('/dashboard/viewer', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (!res.ok) { showToast('Failed to open viewer (' + res.status + ')', true); return; }
      showToast('Launched native TUI viewer for ' + (payload.identity || shortId(payload.job)));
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
        method: 'POST',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: reqId })
      });
      if (res.status === 401) {
        canControl = false;
        showToast('Controls unauthorized (401). Switched to read-only.', true);
        if (lastData) renderAll(lastData);
        return;
      }
      if (!res.ok) {
        showToast('Action ' + action + ' failed (' + res.status + ') for ' + identityId, true);
        return;
      }
      showToast('Accepted ' + action + ' for ' + identityId + ' (' + reqId.slice(0, 8) + ')');
      await refresh();
    } catch (err) {
      showToast('Action error for ' + identityId + ': ' + err.message, true);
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
    const ct = Number(inChunk.value);
    const ss = Number(inSlice.value);
    const rt = Number(inRead.value);
    if (!Number.isInteger(rt) || rt <= 0) {
      schedMsg.className = 'sched-msg err';
      schedMsg.textContent = 'Prefill batch must be a positive integer.';
      return;
    }
    if (!Number.isInteger(ct) || ct <= 0) {
      schedMsg.className = 'sched-msg err';
      schedMsg.textContent = 'chunk_tokens must be a positive integer.';
      return;
    }
    if (!Number.isFinite(ss) || ss <= 0) {
      schedMsg.className = 'sched-msg err';
      schedMsg.textContent = 'slice_seconds must be a positive number.';
      return;
    }
    schedBusy = true;
    schedSubmit.disabled = true;
    schedMsg.className = 'sched-msg';
    schedMsg.textContent = 'Updating scheduler…';
    try {
      const res = await fetch('/dashboard/scheduler', {
        method: 'POST',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chunk_tokens: ct, read_chunk_tokens: rt, slice_seconds: ss })
      });
      if (res.status === 401) {
        canControl = false;
        schedMsg.className = 'sched-msg err';
        schedMsg.textContent = 'Unauthorized (401). Switched to read-only.';
        if (lastData) renderAll(lastData);
        return;
      }
      if (!res.ok) {
        schedMsg.className = 'sched-msg err';
        schedMsg.textContent = 'Scheduler update failed (' + res.status + ').';
        return;
      }
      const updated = await res.json();
      schedDirty = false;
      if (updated && isNum(updated.chunk_tokens)) inChunk.value = String(updated.chunk_tokens);
      if (updated && isNum(updated.slice_seconds)) inSlice.value = String(updated.slice_seconds);
      if (updated && isNum(updated.read_chunk_tokens)) inRead.value = String(updated.read_chunk_tokens);
      schedMsg.className = 'sched-msg ok';
      schedMsg.textContent = 'Updated: chunk_tokens=' + fmtNum(updated && updated.chunk_tokens) + ', read_chunk_tokens=' + fmtNum(updated && updated.read_chunk_tokens) + ', slice_seconds=' + (updated && isNum(updated.slice_seconds) ? updated.slice_seconds : 'unavailable') + '.';
      showToast('Scheduler batch updated');
      await refresh();
    } catch (err) {
      schedMsg.className = 'sched-msg err';
      schedMsg.textContent = 'Scheduler error: ' + err.message;
    } finally {
      schedBusy = false;
      schedSubmit.disabled = false;
    }
  }

  async function refresh() {
    if (inFlight || pollPaused) return;
    inFlight = true;
    try {
      const res = await fetch('/dashboard/data', { cache: 'no-store' });
      if (res.status === 401) {
        canControl = false;
        setConn('err', 'Dashboard unauthorized (401). Retrying…');
        return;
      }
      if (!res.ok) {
        setConn('err', 'Refresh failed (' + res.status + ') · showing last snapshot, retrying…');
        return;
      }
      const data = await res.json();
      canControl=Boolean(data.can_control);
      lastData = data;
      lastOkMs = Date.now();
      renderAll(data);
      setConn('ok', 'Live · 1s');
      updatedAt.textContent = new Date(lastOkMs).toLocaleTimeString();
    } catch (err) {
      const staleSuffix = lastOkMs ? ' · last ok ' + new Date(lastOkMs).toLocaleTimeString() : '';
      setConn('err', 'Network error (' + err.message + ')' + staleSuffix + ' · retrying…');
    } finally {
      inFlight = false;
    }
  }

  // Event bindings
  inChunk.addEventListener('input', () => { schedDirty = true; });
  inSlice.addEventListener('input', () => { schedDirty = true; });
  inRead.addEventListener('input', () => { schedDirty = true; });
  schedForm.addEventListener('submit', submitScheduler);
  retryBtn.addEventListener('click', () => { pollPaused = false; pollBtn.textContent = 'Pause refresh'; refresh(); });
  $('stale-retry').addEventListener('click', () => { pollPaused = false; pollBtn.textContent = 'Pause refresh'; refresh(); });

  pollBtn.addEventListener('click', () => {
    pollPaused = !pollPaused;
    pollBtn.textContent = pollPaused ? 'Resume refresh' : 'Pause refresh';
    if (pollPaused) {
      setConn('warn', 'Paused');
    } else {
      refresh();
    }
  });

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
    ephQuery = '';
    ephSearch.value = '';
    ephClear.hidden = true;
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
      if (!res.ok) showToast('Discover models failed (' + res.status + ')', true);
      else { showToast('Models refreshed'); await refresh(); }
    } catch (err) {
      showToast('Discover error: ' + err.message, true);
    } finally {
      btnDiscover.disabled = false;
    }
  });

  for (const btn of document.querySelectorAll('[data-close]')) {
    btn.addEventListener('click', () => $(btn.dataset.close).close());
  }

  $('form-message').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const to = $('msg-to').value;
    const text = $('msg-text').value.trim();
    if (!to || !text) return;
    try {
      const res = await fetch('/dashboard/message', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ to, text, id: crypto.randomUUID() })
      });
      if (!res.ok) { showToast('Send failed (' + res.status + ')', true); return; }
      dlgMsg.close();
      showToast('Message queued for ' + to);
      await refresh();
    } catch (err) {
      showToast('Message error: ' + err.message, true);
    }
  });

  $('form-spawn').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const identity = $('spawn-id').value;
    const backend = $('spawn-backend').value || undefined;
    const text = $('spawn-text').value.trim();
    if (!identity || !text) return;
    try {
      const res = await fetch('/dashboard/spawn', {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ identity, backend, text, id: crypto.randomUUID() })
      });
      if (!res.ok) { showToast('Spawn failed (' + res.status + ')', true); return; }
      dlgSpawn.close();
      showToast('Spawned ephemeral job on ' + identity);
      await refresh();
    } catch (err) {
      showToast('Spawn error: ' + err.message, true);
    }
  });

  refresh();
  pollTimer = setInterval(refresh, 1000);
})();
</script>
</body>
</html>
"""
