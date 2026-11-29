"""Public metadata projection and self-contained operator dashboard."""
import asyncio
import contextlib
from collections import Counter
import json
import math
import time

from . import storage as dbs, telemetry

_TERMINAL_CONTROLS = {'applied', 'completed', 'done', 'cancelled'}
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


async def _execution_view(service, runtime, subject, execution_id, backends):
    status = await _runtime_get(service, runtime, 'instances/' + execution_id + '/status') or {}
    backend = subject.get('backend')
    inputs=status.get('requests',[])
    counts=Counter(item.get('state') for item in inputs if isinstance(item,dict))
    return {'input_counts':{label:counts[key] if isinstance(status.get('requests'),list) else None for label,key in (('queued','queued'),('running','running'),('completed','complete'),('failed','failed'))},'desired_phase': subject.get('state', 'unknown'),
            'actual_phase': status.get('phase', 'unknown'), 'runtime_revision': status.get('revision'),
            'exhausted': bool(status.get('instance', {}).get('exhausted')),
            'backend': backend, 'locality': backends.get(backend, {}).get('location', 'unknown')}


async def snapshot(service, runtime):
    """Whitelist public metadata at this boundary; never serialize stored objects wholesale."""
    with contextlib.closing(dbs.connect(service['root'])) as db:
        identities = dbs.objects(db, 'identities')
        stations = {station['id']: station for station in dbs.objects(db, 'stations')}
        jobs = dbs.objects(db, 'ephemera')
        controls = dbs.objects(db, 'control_intents')
        sources = dbs.objects(db, 'sources')
        source_status = dbs.objects(db, 'source_status')
        cursors = {row['id']: json.loads(row['body'])
                   for row in db.execute("SELECT id, body FROM objects WHERE kind='cursors'")}
        recent = [dict(row) for row in db.execute('SELECT id, type, at FROM events ORDER BY seq DESC LIMIT 20')]
        delivery_rows = list(db.execute('SELECT target, status, COUNT(*) AS n FROM deliveries GROUP BY target, status'))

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
    scheduled_jobs = []
    with contextlib.closing(dbs.connect(service['root'])) as db:
        scheduled_jobs = dbs.objects(db, 'scheduled_jobs')
    backends_list = []
    with contextlib.suppress(Exception):
        backends_map = await runtime(service, 'backends')
        if isinstance(backends_map, dict):
            backends_list = sorted(backends_map.keys())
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
<title>Agent Events Dashboard</title>
<style>
:root{color-scheme:light;--bg:#fff9f5;--paper:#fffdfb;--ink:#28262b;--ink-soft:#5d565b;--ink-faint:#766d71;
--accent:#9f3b52;--accent-bright:#e9687e;--accent-wash:#f9eae6;--line:#9a858a;--line-soft:#e5d9d7;
--shadow:#e9d9d6;--dark:#29272c;--dark-2:#343137;--dark-line:#4a4549;--dark-text:#fff5ef;--dark-soft:#cfc3bf;
--pink-shadow:#e8b7b8;--warn:#e7bd8d;--danger:#ff9ead;--ok:#d4d6b8;font-family:ui-sans-serif,system-ui,sans-serif;}
*{box-sizing:border-box;}
[hidden] { display: none !important; }
body{margin:0;color:var(--ink);font-size:14px;line-height:1.45;font-variant-numeric:tabular-nums;
background:radial-gradient(circle at 88% 4%,#ffd8d8,transparent 24%),var(--bg);min-height:100vh;}
header{max-width:1840px;margin:0 auto;display:flex;justify-content:space-between;gap:10px 20px;
align-items:flex-end;flex-wrap:wrap;padding:20px 16px 14px;position:relative;}
header::after{content:'';position:absolute;bottom:0;left:16px;right:16px;border-bottom:2px solid var(--dark);}
.brandbox{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;}
h1{margin:0;font-size:clamp(34px,4.2vw,54px);line-height:.92;letter-spacing:-.07em;font-weight:900;}
h1 em{font-style:normal;color:var(--accent-bright);}
.brand-sub{color:var(--ink-faint);font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;}
h2{font-size:clamp(18px,1.7vw,22px);line-height:1.05;letter-spacing:-.045em;margin:22px 0 10px;font-weight:900;
display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap;}
h2 small{font-size:11px;font-weight:700;letter-spacing:.04em;color:var(--ink-faint);text-transform:uppercase;}
main{max-width:1840px;margin:0 auto;padding:14px 16px 52px;}
button{background:var(--paper);color:var(--ink);border:2px solid var(--dark);border-radius:0;padding:6px 11px;
cursor:pointer;font:800 12px/1.25 ui-sans-serif,system-ui,sans-serif;box-shadow:3px 3px 0 var(--shadow);}
button:hover:not(:disabled){border-color:var(--accent);color:var(--accent);}
button:active:not(:disabled){transform:translate(1px,1px);box-shadow:1px 1px 0 var(--shadow);}
button:disabled{opacity:.5;cursor:not-allowed;}
button:focus-visible,input:focus-visible{outline:3px solid var(--accent-bright);outline-offset:2px;}
input[type="number"]{background:var(--paper);color:var(--ink);border:2px solid var(--dark);border-radius:0;
padding:5px 8px;font:700 13px/1.2 ui-sans-serif,system-ui,sans-serif;width:110px;}
.status-bar{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;justify-content:space-between;
margin-bottom:14px;padding:8px 12px;background:var(--paper);border:1px solid var(--line);box-shadow:3px 3px 0 var(--shadow);font-size:12px;}
.status-left,.status-right{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;}
.pill{display:inline-block;padding:2px 7px;font:800 11px/1.3 ui-sans-serif,system-ui,sans-serif;
text-transform:uppercase;letter-spacing:.05em;border:1px solid var(--dark);background:var(--accent-wash);color:var(--ink);}
.pill.ok{background:#edf0df;border-color:#5a6537;color:#333b1d;}
.pill.warn{background:#fdf0df;border-color:#9e6b35;color:#623d15;}
.pill.danger{background:#ffe5ea;border-color:var(--accent);color:var(--accent);}
.action-msg{font-weight:700;color:var(--accent);margin-left:4px;}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:16px;}
.metric{background:var(--paper);border:1px solid var(--line);box-shadow:3px 3px 0 var(--shadow);padding:9px 12px;min-width:0;}
.metric.dark{background:var(--dark);color:var(--dark-text);border:2px solid var(--dark);box-shadow:4px 4px 0 var(--pink-shadow);}
.metric .label{font-size:10px;text-transform:uppercase;letter-spacing:.08em;color:var(--ink-faint);font-weight:800;}
.metric.dark .label{color:var(--dark-soft);}
.metric .value{font:900 clamp(19px,1.7vw,24px)/1.1 ui-sans-serif,system-ui,sans-serif;letter-spacing:-.04em;margin:3px 0 1px;overflow-wrap:anywhere;}
.metric .sub{font-size:11px;color:var(--ink-soft);overflow-wrap:anywhere;}
.metric.dark .sub{color:var(--dark-soft);}
.two-col{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:14px;}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));}
.card{background:var(--paper);border:1px solid var(--line);box-shadow:4px 4px 0 var(--shadow);padding:13px 15px;min-width:0;}
article.card{background:var(--dark);color:var(--dark-text);border:2px solid var(--dark);
box-shadow:6px 6px 0 var(--pink-shadow);padding:15px 16px 13px;display:flex;flex-direction:column;}
article.card:hover{box-shadow:6px 6px 0 var(--accent-bright);}
.card-head{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:6px;margin-bottom:8px;}
.card-title{font-size:20px;font-weight:900;letter-spacing:-.04em;line-height:1.1;overflow-wrap:anywhere;}
.badges{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:9px;}
.badge{display:inline-block;font:800 11px/1.25 ui-sans-serif,system-ui,sans-serif;letter-spacing:.02em;
padding:3px 6px;border:1px solid var(--dark-line);background:var(--dark-2);color:var(--dark-soft);overflow-wrap:anywhere;}
.badge.ok{border-color:var(--ok);color:var(--ok);}
.badge.warn{border-color:var(--warn);color:var(--warn);}
.badge.danger{border-color:var(--danger);color:var(--danger);}
.badge.light{background:var(--accent-wash);border-color:var(--line);color:var(--ink);}
.badge.light.ok{background:#edf0df;border-color:#687344;color:#2e3619;}
.badge.light.warn{background:#fdf0df;border-color:#a57641;color:#5c3a16;}
.badge.light.danger{background:#ffe5ea;border-color:var(--accent);color:var(--accent);}
.meta{font-size:12px;color:var(--ink-soft);line-height:1.45;margin:4px 0;overflow-wrap:anywhere;}
.meta strong{color:var(--ink);}
article.card .meta{color:var(--dark-soft);}
article.card .meta strong{color:var(--dark-text);}
.kv-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;}
.kv{border:1px solid var(--line-soft);background:var(--bg);padding:7px 9px;min-width:0;}
.kv .k{font-size:10px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink-faint);font-weight:800;}
.kv .v{font:800 15px/1.2 ui-sans-serif,system-ui,sans-serif;margin-top:2px;overflow-wrap:anywhere;}
.kv .s{font-size:11px;color:var(--ink-soft);margin-top:2px;}
.bar{height:7px;background:var(--line-soft);border:1px solid var(--line);margin-top:5px;position:relative;}
.bar i{display:block;height:100%;background:var(--accent-bright);max-width:100%;}
.bar i.high{background:var(--accent);}
.exec-strip{display:grid;grid-template-columns:repeat(4,1fr);gap:5px;margin:8px 0;text-align:center;}
.exec-box{border:1px solid var(--dark-line);background:var(--dark-2);padding:4px 3px;}
.exec-box span{display:block;font-size:9px;text-transform:uppercase;letter-spacing:.06em;color:var(--dark-soft);}
.exec-box b{font-size:14px;color:var(--dark-text);}
.actions{display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding-top:11px;align-items:center;}
.actions button{background:var(--dark-2);color:var(--dark-text);border:1px solid var(--dark-line);box-shadow:none;padding:5px 10px;}
.actions button:hover:not(:disabled){border-color:var(--accent-bright);color:var(--accent-bright);}
.actions button.warn{border-color:#8e765c;}
.actions button.danger{border-color:#9e6073;}
.sched-form{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;margin-top:10px;padding-top:10px;border-top:1px solid var(--line-soft);}
.sched-form label{display:flex;flex-direction:column;gap:3px;font-size:11px;font-weight:800;text-transform:uppercase;letter-spacing:.05em;color:var(--ink-soft);}
.sched-msg{font-size:12px;font-weight:700;margin-top:6px;min-height:16px;}
.sched-msg.err{color:var(--accent);}
.sched-msg.ok{color:#335c2a;}
.tbl-wrap{overflow-x:auto;}
table{width:100%;min-width:540px;border-collapse:collapse;font-size:12px;}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line-soft);vertical-align:top;}
th{font-size:10px;text-transform:uppercase;letter-spacing:.07em;color:var(--ink-faint);font-weight:800;border-bottom:2px solid var(--dark);white-space:nowrap;}
td{overflow-wrap:normal;}
.empty{padding:16px;border:2px dashed var(--line);color:var(--ink-soft);font-size:13px;background:var(--paper);}
.muted{color:var(--ink-faint);}
@media (max-width:640px){header{padding-top:14px;}.actions button{min-height:38px;}input[type="number"]{width:100%;}.sched-form label{flex:1 1 120px;}}
</style>
</head>
<body>
<header>
  <div class="brandbox"><h1>Agent<em>Events</em></h1><span class="brand-sub">Coin2OS</span></div>
  <div class="status-right"><span id="mode-pill" class="pill">Read-only</span><button id="retry-btn" type="button" hidden>Retry now</button></div>
</header>
<main>
  <div class="status-bar">
    <div class="status-left"><span id="conn-pill" class="pill warn">Connecting</span><span id="conn-status">Connecting to local agents…</span><span id="action-msg" class="action-msg"></span></div>
    <div class="status-right"><span id="updated-at" class="muted"></span></div>
  </div>
  <section id="summary" class="summary"></section>
  <h2>Persistent Agents <small id="agents-sub"></small></h2>
  <section id="cards" class="grid"></section>
  <div class="two-col">
    <section>
      <h2>Host &amp; GPU Telemetry <small id="host-sub"></small></h2>
      <div id="host-box" class="card"></div>
    </section>
    <section>
      <h2>Generation &amp; Scheduler <small id="gen-sub"></small></h2>
      <div class="card">
        <div id="gen-box"></div>
        <div id="sched-view"></div>
        <form id="sched-form" class="sched-form" hidden>
          <label>Chunk tokens<input id="in-chunk" type="number" min="1" step="1" required></label>
          <label>Prefill batch<input id="in-read" type="number" min="1" step="1" required></label>
          <label>Slice seconds<input id="in-slice" type="number" min="0.01" step="any" required></label>
          <button id="sched-submit" type="submit">Apply batch</button>
        </form>
        <div id="sched-msg" class="sched-msg"></div>
      </div>
    </section>
  </div>
  <h2>Ephemera <small id="ephemera-sub"></small></h2>
  <section id="ephemera" class="card"></section>
  <div class="two-col">
    <section>
      <h2>Schedules <small id="schedules-sub"></small></h2>
      <div id="schedules" class="card"></div>
    </section>
    <section>
      <h2>Recent Lifecycle <small id="lifecycle-sub"></small></h2>
      <div id="lifecycle" class="card"></div>
    </section>
  </div>
</main>
<script>
(() => {
  let canControl = false;
  let pollTimer = null;
  let inFlight = false;
  let lastData = null;
  let lastOkMs = 0;
  let schedDirty = false;
  let schedBusy = false;
  const inflightIds = new Set();

  const $ = (id) => document.getElementById(id);
  const connPill = $('conn-pill');
  const connStatus = $('conn-status');
  const actionMsg = $('action-msg');
  const modePill = $('mode-pill');
  const retryBtn = $('retry-btn');
  const updatedAt = $('updated-at');
  const summaryEl = $('summary');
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

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function isNum(v) { return typeof v === 'number' && Number.isFinite(v); }
  function fmtNum(v, d) { return isNum(v) ? (d ? v.toFixed(d) : String(Math.round(v))) : 'unavailable'; }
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
      if (isNum(ic.prompt_tokens)) parts.push('prompt ' + fmtNum(ic.prompt_tokens));
      if (isNum(ic.generated_tokens)) parts.push('gen ' + fmtNum(ic.generated_tokens));
      if (isNum(ic.cache_tokens)) parts.push('cache ' + fmtNum(ic.cache_tokens));
      if (isNum(ic.kept_tokens)) parts.push('kept ' + fmtNum(ic.kept_tokens));
      return parts.length ? 'active: ' + parts.join(' · ') : 'active: unavailable';
    }
    const latest = im && im.tokens && im.tokens.latest;
    if (latest && (isNum(latest.prompt_tokens) || isNum(latest.completion_tokens) || isNum(latest.cached_tokens))) {
      const parts = [];
      if (isNum(latest.prompt_tokens)) parts.push('prompt ' + fmtNum(latest.prompt_tokens));
      if (isNum(latest.completion_tokens)) parts.push('out ' + fmtNum(latest.completion_tokens));
      if (isNum(latest.cached_tokens)) parts.push('cache ' + fmtNum(latest.cached_tokens));
      if (im && isNum(im.cache_reuse_ratio)) parts.push('reuse ' + fmtPct(im.cache_reuse_ratio * 100));
      return 'last completed: ' + parts.join(' · ');
    }
    if (ic && (isNum(ic.last_prefill_tokens) || isNum(ic.last_cache_tokens) || isNum(ic.last_kept_tokens))) {
      const parts = [];
      if (isNum(ic.last_prefill_tokens)) parts.push('prefill ' + fmtNum(ic.last_prefill_tokens));
      if (isNum(ic.last_cache_tokens)) parts.push('cache ' + fmtNum(ic.last_cache_tokens));
      if (isNum(ic.last_kept_tokens)) parts.push('kept ' + fmtNum(ic.last_kept_tokens));
      return 'last chunk: ' + parts.join(' · ');
    }
    return 'unavailable';
  }
  function phaseClass(p) {
    if (p === 'active' || p === 'idle' || p === 'running' || p === 'queued') return 'ok';
    if (p === 'paused' || p === 'creating' || p === 'unknown') return 'warn';
    if (p === 'stopped' || p === 'deleted' || p === 'failed') return 'danger';
    return '';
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

  function makeGauge(label, valueText, subText, pct) {
    const box = el('div', 'kv');
    box.append(el('div', 'k', label), el('div', 'v', valueText));
    if (subText) box.append(el('div', 's', subText));
    if (isNum(pct)) {
      const clamped = Math.max(0, Math.min(100, pct));
      const bar = el('div', 'bar');
      const fill = el('i', clamped >= 85 ? 'high' : '');
      fill.style.width = clamped.toFixed(1) + '%';
      bar.append(fill);
      box.append(bar);
    }
    return box;
  }

  function setConn(state, text) {
    connPill.className = 'pill ' + (state === 'ok' ? 'ok' : state === 'err' ? 'danger' : 'warn');
    connPill.textContent = state === 'ok' ? 'Live' : state === 'err' ? 'Stale' : 'Connecting';
    connStatus.textContent = text;
    retryBtn.hidden = state === 'ok';
  }

  function renderSummary(data) {
    summaryEl.replaceChildren();
    const c = data.counts || {};
    const src = c.sources || {};
    const m = data.metrics || null;
    const g = (data.telemetry && data.telemetry.generation) || null;
    const natLabel = (g && g.native_chunk_label) || 'Last completed native chunk';
    const ewmaLabel = (g && g.live_ewma_label) || 'Runtime native-chunk EWMA';
    const items = [
      ['Identities', isNum(c.identities) ? c.identities : 'unavailable', 'Ephemera: ' + (isNum(c.children) ? c.children : 'unavailable'), false],
      ['Pending Queues', (isNum(c.pending_deliveries) ? c.pending_deliveries : '—') + ' del / ' + (isNum(c.pending_controls) ? c.pending_controls : '—') + ' ctrl', 'Sources healthy: ' + (isNum(src.healthy) ? src.healthy : '—') + ' / ' + (isNum(src.total) ? src.total : '—'), false],
      ['Native Chunk Speed', g && g.available ? fmtRate(g.native_chunk_tps) : 'unavailable', natLabel, true],
      ['Runtime Live Speed', g && g.available ? fmtRate(g.live_ewma_tps) : 'unavailable', ewmaLabel, true],
      ['Gen Queue / Run', g && g.available && (isNum(g.queued) || isNum(g.running)) ? fmtNum(g.queued) + ' / ' + fmtNum(g.running) : 'unavailable', g && g.available ? 'prompt ' + fmtNum(g.prompt_tokens) + ' · gen ' + fmtNum(g.generated_tokens) : 'generation telemetry absent', false],
      ['Runtime Requests', m && m.available && m.totals ? fmtNum(m.totals.requests) : 'unavailable', m && m.available && m.totals ? 'failed ' + fmtNum(m.totals.failed) + ' · reuse ' + (isNum(m.totals.cache_reuse_ratio) ? (m.totals.cache_reuse_ratio * 100).toFixed(1) + '%' : 'unavailable') : 'runtime metrics unavailable', false],
    ];
    for (const [label, value, sub, dark] of items) {
      const box = el('div', dark ? 'metric dark' : 'metric');
      box.append(el('div', 'label', label), el('div', 'value', value), el('div', 'sub', sub));
      summaryEl.append(box);
    }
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
      const card = el('article', 'card');
      const head = el('div', 'card-head');
      head.append(el('div', 'card-title', item.name || item.id), el('span', 'badge', item.id));
      card.append(head);

      const badges = el('div', 'badges');
      badges.append(
        el('span', 'badge ' + phaseClass(item.desired_phase), 'desired: ' + (item.desired_phase || 'unknown')),
        el('span', 'badge ' + phaseClass(item.actual_phase), 'actual: ' + (item.actual_phase || 'unknown')),
        el('span', 'badge', (item.backend || 'none') + ' · ' + (item.locality || 'unknown'))
      );
      if (item.exhausted) badges.append(el('span', 'badge danger', 'exhausted'));
      if (isNum(item.runtime_revision)) badges.append(el('span', 'badge', 'rev ' + item.runtime_revision));
      card.append(badges);

      const ic = instCounts[item.instance] || item.input_counts || null;
      const im = instMetrics[item.instance] || null;
      const strip = el('div', 'exec-strip');
      for (const [k, lbl] of [['queued', 'Queued'], ['running', 'Running'], ['completed', 'Done'], ['failed', 'Failed']]) {
        const b = el('div', 'exec-box');
        b.append(el('span', '', lbl), el('b', '', ic && isNum(ic[k]) ? ic[k] : '—'));
        strip.append(b);
      }
      card.append(strip);

      const grants = item.station_grants || {};
      const mcp = (grants.mcp_servers && grants.mcp_servers.length) ? grants.mcp_servers.join(', ') : 'none';
      const c = item.counts || {};
      const mSpeed = el('div', 'meta');
      mSpeed.append(el('strong', '', 'Speed: '), document.createTextNode(fmtInstSpeed(ic, im)));
      const mCtx = el('div', 'meta');
      mCtx.append(el('strong', '', 'Context/Cache: '), document.createTextNode(fmtInstCtx(ic, im)));
      const m1 = el('div', 'meta');
      m1.append(el('strong', '', 'Station: '), document.createTextNode((item.station || 'none') + ' · '), el('strong', '', 'MCP: '), document.createTextNode(mcp));
      const m2 = el('div', 'meta');
      m2.append(el('strong', '', 'Grants: '), document.createTextNode('read=' + (grants.read_paths ? grants.read_paths.length : 0) + ', write=' + (grants.write_paths ? grants.write_paths.length : 0) + ', knowledge=' + Boolean(grants.knowledge) + ', compaction=' + Boolean(item.compaction)));
      const m3 = el('div', 'meta');
      m3.append(el('strong', '', 'Backlog: '), document.createTextNode('deliveries=' + (isNum(c.pending_deliveries) ? c.pending_deliveries : 0) + ', controls=' + (isNum(c.pending_controls) ? c.pending_controls : 0) + ', ephemera=' + (isNum(c.children) ? c.children : 0)));
      card.append(mSpeed, mCtx, m1, m2, m3);

      if (canControl) {
        const actions = el('div', 'actions');
        const busy = inflightIds.has(item.id);
        for (const [act, cls, label] of [['pause', 'warn', 'Pause'], ['resume', '', 'Resume'], ['stop', 'danger', 'Stop']]) {
          const btn = el('button', cls, busy ? '…' : label);
          btn.type = 'button';
          btn.disabled = busy;
          btn.addEventListener('click', () => sendAction(item.id, act));
          actions.append(btn);
        }
        const viewBtn = el('button', '', 'View');
        viewBtn.type = 'button';
        viewBtn.addEventListener('click', () => fetch('/dashboard/viewer', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ identity: item.id })
        }));
        actions.append(viewBtn);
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
      hostBox.append(el('div', 'meta', 'Host & GPU telemetry: unavailable'));
      return;
    }
    const grid = el('div', 'kv-grid');
    const ramPct = isNum(h.ram_used_bytes) && isNum(h.ram_total_bytes) && h.ram_total_bytes > 0 ? (h.ram_used_bytes / h.ram_total_bytes) * 100 : null;
    const swapPct = isNum(h.swap_used_bytes) && isNum(h.swap_total_bytes) && h.swap_total_bytes > 0 ? (h.swap_used_bytes / h.swap_total_bytes) * 100 : null;
    const vramPct = isNum(h.vram_used_bytes) && isNum(h.vram_total_bytes) && h.vram_total_bytes > 0 ? (h.vram_used_bytes / h.vram_total_bytes) * 100 : null;
    grid.append(
      makeGauge('Host RAM', isNum(h.ram_used_bytes) ? fmtBytes(h.ram_used_bytes) : 'unavailable', 'total ' + fmtBytes(h.ram_total_bytes) + ' · OS MemAvailable (not GPU headroom): ' + fmtBytes(h.ram_available_bytes), ramPct),
      makeGauge('Swap', isNum(h.swap_used_bytes) ? fmtBytes(h.swap_used_bytes) : 'unavailable', 'total ' + fmtBytes(h.swap_total_bytes), swapPct),
      makeGauge('GPU VRAM', isNum(h.vram_used_bytes) ? fmtBytes(h.vram_used_bytes) : 'unavailable', 'total ' + fmtBytes(h.vram_total_bytes) + ' · excludes shared host/SVM allocations', vramPct),
      makeGauge('GPU Busy', fmtPct(h.gpu_busy_percent), 'utilization', h.gpu_busy_percent),
      makeGauge('GPU Temp', isNum(h.gpu_temp_c) ? h.gpu_temp_c.toFixed(1) + ' °C' : 'unavailable', 'thermal'),
      makeGauge(h.power_sensor_label === 'PPT' ? 'APU Package Power' : 'Hardware Power', isNum(h.gpu_power_w) ? h.gpu_power_w.toFixed(1) + ' W' : 'unavailable', 'draw'),
      makeGauge('GPU Clock', isNum(h.gpu_clock_mhz) ? Math.round(h.gpu_clock_mhz) + ' MHz' : 'unavailable', 'frequency')
    );
    const memory = telemetry.memory || {};
    grid.append(makeGauge('Allocatable GPU headroom', (isNum(memory.headroom_bytes) && memory.headroom_bytes < 0 ? '−' + fmtBytes(-memory.headroom_bytes) : fmtBytes(memory.headroom_bytes)), 'Runtime admission headroom'));
    if (isNum(memory.server_used_bytes)) grid.append(makeGauge('Runtime accounted memory', fmtBytes(memory.server_used_bytes), 'limit ' + fmtBytes(memory.server_limit_bytes)));
    hostBox.append(grid);
    if (memory.accounting) hostBox.append(el('div', 'meta', memory.accounting));
    if (memory.models && memory.models.length) {
      hostBox.append(el('div', 'meta', 'Configured model footprint estimates; not asserted resident allocations. Do not add to OS RAM or VRAM.'));
      hostBox.append(makeTable(['Model', 'Footprint', 'Weights', 'Weights reclaimable'], memory.models.map(model => [
        model.id, fmtBytes(model.memory_bytes), fmtBytes(model.weights_bytes),
        typeof model.weights_reclaimable === 'boolean' ? (model.weights_reclaimable ? 'yes' : 'no') : 'unavailable'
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
    $('gen-sub').textContent = (g && g.available) || (m && m.available) ? 'available' : 'unavailable';

    const kv = el('div', 'kv-grid');
    kv.append(
      makeGauge((g && g.native_chunk_label) || 'Last completed native chunk', g && g.available ? fmtRate(g.native_chunk_tps) : 'unavailable', 'native chunk speed'),
      makeGauge((g && g.live_ewma_label) || 'Runtime native-chunk EWMA', g && g.available ? fmtRate(g.live_ewma_tps) : 'unavailable', 'rolling native-chunk estimate')
    );
    if (m && m.available && m.totals) {
      const mt = m.totals;
      const tok = (mt.tokens && mt.tokens.total) || {};
      kv.append(
        makeGauge('Avg Latency', isNum(mt.wall_seconds_avg) ? mt.wall_seconds_avg.toFixed(2) + 's' : 'unavailable', 'first out: ' + (isNum(mt.first_output_seconds_avg) ? mt.first_output_seconds_avg.toFixed(2) + 's' : 'unavailable')),
        makeGauge('Runtime Tokens', fmtNum(tok.total_tokens), 'cached: ' + fmtNum(tok.cached_tokens))
      );
      if (isNum(mt.native_decode_tps_avg)) {
        kv.append(makeGauge('Completed Decode Avg', fmtRate(mt.native_decode_tps_avg), 'persisted decode average'));
      }
    }
    genBox.append(kv);

    const meta = el('div', 'meta');
    meta.style.marginTop = '10px';
    if (s && s.available) {
      meta.append(
        el('strong', '', 'Scheduler batch: '),
        document.createTextNode('chunk_tokens=' + fmtNum(s.chunk_tokens) + ' · slice_seconds=' + (isNum(s.slice_seconds) ? s.slice_seconds : 'unavailable'))
      );
    } else {
      meta.append(el('strong', '', 'Scheduler batch: '), document.createTextNode('unavailable'));
    }
    schedView.append(meta);

    const canEdit = canControl && Boolean(s && s.available && s.can_control === true);
    schedForm.hidden = !canEdit;
    if (canEdit && !schedDirty && !schedBusy && document.activeElement !== inChunk && document.activeElement !== inSlice && document.activeElement !== inRead) {
      if (isNum(s.chunk_tokens)) inChunk.value = String(s.chunk_tokens);
      if (isNum(s.slice_seconds)) inSlice.value = String(s.slice_seconds);
      if (isNum(s.read_chunk_tokens)) inRead.value = String(s.read_chunk_tokens);
    }
  }

  function renderEphemera(data) {
    ephemeraEl.replaceChildren();
    const items = (data.children && data.children.items) || [];
    const inst = (data.telemetry && data.telemetry.instances) || {};
    const instMetrics = (data.metrics && data.metrics.instances) || {};
    $('ephemera-sub').textContent = items.length + ' tracked';
    if (!items.length) {
      ephemeraEl.append(el('div', 'meta', 'No ephemera currently tracked.'));
      return;
    }
    const rows = items.map((c) => {
      const ic = inst[c.id] || c.input_counts || null;
      const im = instMetrics[c.id] || null;
      const stateBadge = el('span', 'badge light ' + phaseClass(c.actual_phase), (c.desired_phase || 'unknown') + ' → ' + (c.actual_phase || 'unknown'));
      const qrcf = ic ? [ic.queued, ic.running, ic.completed, ic.failed].map((v) => isNum(v) ? v : '—').join('/') : 'unavailable';
      return [c.id, c.parent || 'none', stateBadge, (c.backend || 'none') + ' (' + (c.locality || 'unknown') + ')', c.station || 'none', qrcf, fmtInstSpeed(ic, im), fmtInstCtx(ic, im), fmtAge(c.created_at, data.generated_at)];
    });
    ephemeraEl.append(makeTable(['ID', 'Parent', 'State', 'Backend', 'Station', 'Q/R/C/F', 'Speed', 'Context / Cache', 'Age'], rows));
  }

  function renderSchedules(schedules) {
    schedulesEl.replaceChildren();
    const list = schedules || [];
    $('schedules-sub').textContent = list.length + ' configured';
    if (!list.length) {
      schedulesEl.append(el('div', 'meta', 'No schedules registered.'));
      return;
    }
    const rows = list.map((s) => [
      s.id,
      s.kind || 'timer',
      el('span', 'badge light ' + (s.enabled ? 'ok' : 'warn'), s.enabled ? 'enabled' : 'disabled'),
      s.cron || 'unavailable',
      s.timezone || 'unavailable',
      fmtDateTime(s.next_due)
    ]);
    schedulesEl.append(makeTable(['ID', 'Kind', 'Status', 'Cron', 'TZ', 'Next Due'], rows));
  }

  function renderLifecycle(lifecycle) {
    lifecycleEl.replaceChildren();
    const recent = (lifecycle && lifecycle.recent) || [];
    $('lifecycle-sub').textContent = recent.length + ' recent';
    if (!recent.length) {
      lifecycleEl.append(el('div', 'meta', 'No lifecycle events recorded.'));
      return;
    }
    const rows = recent.slice(0, 15).map((ev) => [fmtTime(ev.at), ev.type || 'unknown', ev.id || 'unknown']);
    lifecycleEl.append(makeTable(['Time', 'Type', 'Event ID'], rows));
  }

  function renderAll(data) {
    modePill.textContent = canControl ? 'Operator controls' : 'Read-only';
    modePill.className = 'pill ' + (canControl ? 'ok' : '');
    renderSummary(data);
    renderCards(data);
    renderHost(data.telemetry || null);
    renderGenAndScheduler(data);
    renderEphemera(data);
    renderSchedules(data.schedules || []);
    renderLifecycle(data.lifecycle || null);
  }

  async function sendAction(identityId, action) {
    if (!canControl || inflightIds.has(identityId)) return;
    const reqId = crypto.randomUUID();
    inflightIds.add(identityId);
    actionMsg.textContent = 'Sending ' + action + ' → ' + identityId + '…';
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
        actionMsg.textContent = 'Controls unauthorized (401). Switched to read-only.';
        if (lastData) renderAll(lastData);
        return;
      }
      if (!res.ok) {
        actionMsg.textContent = 'Action ' + action + ' failed (' + res.status + ') for ' + identityId + '.';
        return;
      }
      actionMsg.textContent = 'Accepted ' + action + ' for ' + identityId + ' (' + reqId.slice(0, 8) + ').';
      await refresh();
    } catch (err) {
      actionMsg.textContent = 'Action error for ' + identityId + ': ' + err.message;
    } finally {
      inflightIds.delete(identityId);
      if (lastData) renderCards(lastData);
    }
  }

  async function submitScheduler(ev) {
    ev.preventDefault();
    if (!canControl || schedBusy) return;
    const ct = Number(inChunk.value);
    const ss = Number(inSlice.value);
    const rt = Number(inRead.value);
    if (!Number.isInteger(rt) || rt <= 0) { schedMsg.textContent = "Prefill batch must be a positive integer."; return; }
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
      schedMsg.textContent = 'Scheduler updated: chunk_tokens=' + fmtNum(updated && updated.chunk_tokens) + ', slice_seconds=' + (updated && isNum(updated.slice_seconds) ? updated.slice_seconds : 'unavailable') + '.';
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
    if (inFlight) return;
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
      setConn('ok', 'Live · 1s polling');
      updatedAt.textContent = 'Updated ' + new Date(lastOkMs).toLocaleTimeString();
    } catch (err) {
      const staleSuffix = lastOkMs ? ' · last ok ' + new Date(lastOkMs).toLocaleTimeString() : '';
      setConn('err', 'Network error (' + err.message + ')' + staleSuffix + ' · retrying…');
    } finally {
      inFlight = false;
    }
  }

  inChunk.addEventListener('input', () => { schedDirty = true; });
  inSlice.addEventListener('input', () => { schedDirty = true; });
  inRead.addEventListener('input', () => { schedDirty = true; });
  schedForm.addEventListener('submit', submitScheduler);
  retryBtn.addEventListener('click', () => refresh());

  refresh();
  pollTimer = setInterval(refresh, 1000);
})();
</script>
</body>
</html>
"""
