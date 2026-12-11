"""View and control installed agent profiles through public APIs and user services."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys
import subprocess
import time
import urllib.request
from cointos_scheduler.client import call
from .health_guardian import restart_window

HOME = Path.home()
RUNTIME = HOME / '.local/state/cointos-scheduler/trial'
EVENTS = HOME / '.local/state/cointos/trial'
WORK = EVENTS / 'workspace'
RURL, EURL = 'http://127.0.0.1:4210', 'http://127.0.0.1:4220'
UNITS = ['cointos-scheduler-trial.service', 'cointos-trial.service']
PROFILE = 'trial'


def _service_units(profile, targets):
    unit_map = {
        'cointos': f'cointos@{profile}.service' if profile != 'trial' else 'cointos-trial.service',
        'scheduler': f'cointos-scheduler@{profile}.service' if profile != 'trial' else 'cointos-scheduler-trial.service',
        'inference': 'cointos-inference.service',
        'messenger': 'cointos-messenger.service',
        'sidecar': 'cointos-health-sidecar.service',
    }
    if not targets:
        return [unit_map['cointos']]
    resolved = []
    for t in targets:
        if t == 'all':
            for key in ('inference', 'scheduler', 'cointos', 'messenger', 'sidecar'):
                if unit_map[key] not in resolved:
                    resolved.append(unit_map[key])
        elif t in unit_map:
            if unit_map[t] not in resolved:
                resolved.append(unit_map[t])
        elif t.endswith('.service'):
            if t not in resolved:
                resolved.append(t)
        else:
            raise ValueError(f'unknown service target: {t} (valid: {", ".join(unit_map)}, all)')
    return resolved


def _systemctl_user(args_list):
    """Run systemctl --user, falling back to sudo -A --machine=<user>@.host when bus is unavailable."""
    env = dict(os.environ)
    uid = os.getuid()
    env.setdefault('XDG_RUNTIME_DIR', f'/run/user/{uid}')
    env.setdefault('DBUS_SESSION_BUS_ADDRESS', f'unix:path=/run/user/{uid}/bus')
    res = subprocess.run(['systemctl', '--user', *args_list], env=env, capture_output=True, text=True)
    if res.returncode == 0:
        if res.stdout.strip():
            print(res.stdout.strip())
        return
    stderr = (res.stderr or '').strip()
    if 'Failed to connect to bus' in stderr or 'No data available' in stderr or 'Transport endpoint' in stderr:
        askpass = HOME / '.local/bin/sudo-askpass'
        if askpass.is_file():
            env['SUDO_ASKPASS'] = str(askpass)
            user = getpass.getuser()
            cmd = ['sudo', '-A', 'systemctl', f'--machine={user}@.host', '--user', *args_list]
            subprocess.run(cmd, env=env, check=True)
            return
    raise RuntimeError(stderr or f'systemctl --user {" ".join(args_list)} failed (rc={res.returncode})')


def _health_report(profile):
    from . import health_sidecar
    tok_ev = health_sidecar._read_token(HOME / '.local/state/cointos' / profile / 'token')
    tok_rt = health_sidecar._read_token(HOME / '.local/state/cointos-scheduler' / profile / 'token')
    checks = [
        ('cointos', EURL + '/identities', tok_ev, 'cointos-service serve'),
        ('cointos-scheduler', RURL + '/backends', tok_rt, 'cointos-scheduler serve'),
        ('halogen', 'http://127.0.0.1:8731/health', None, 'flash_serve'),
        ('cointos-messenger', 'http://127.0.0.1:4225/health', None, 'cointos.messenger'),
        ('cointos-health-sidecar', None, None, 'cointos.health_sidecar'),
    ]
    rows = []
    for name, url, tok, substr in checks:
        procs = health_sidecar.find_process_rss_mb(substr)
        pid_str = str(procs[0][0]) if procs else '-'
        rss_mb = round(sum(p[1] for p in procs), 1) if procs else 0.0
        if url:
            ok, info = health_sidecar.probe_http(url, tok, timeout=3.0)
            http_str = 'OK' if ok else f'ERR ({info[:40]})'
        else:
            ok = bool(procs)
            http_str = 'UP' if procs else 'DOWN'
        rows.append({'service': name, 'ok': ok, 'status': http_str, 'pid': pid_str, 'rss_mib': rss_mb})
    mem = health_sidecar.read_meminfo()
    avail_gb = round(mem.get('MemAvailable', 0) / (1024 * 1024), 1)
    swap_tot = mem.get('SwapTotal', 0)
    swap_used = swap_tot - mem.get('SwapFree', 0)
    swap_pct = round((swap_used / swap_tot) * 100.0, 1) if swap_tot else 0.0
    return {'services': rows, 'mem_available_gib': avail_gb, 'swap_used_pct': swap_pct}


def api(component, action, body=None):
    root, url = (RUNTIME, RURL) if component == 'runtime' else (EVENTS, EURL)
    return call(url, (root / 'token').read_text().strip(), action, body)


def wait(url):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + '/health', timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(.2)
    raise RuntimeError('service did not become healthy: ' + url)


SETTLE_SECONDS = 10
SERVICE_URLS = {'cointos-inference.service': 'http://127.0.0.1:8731'}
SERVICE_TARGETS = {'cointos-inference.service': 'inference'}


def _restart_targets(units):
    """Maintenance targets covering the profile-aware units being restarted."""
    names = dict(SERVICE_TARGETS)
    names['cointos-scheduler@' + PROFILE + '.service'] = 'scheduler'
    names['cointos@' + PROFILE + '.service'] = 'cointos'
    return sorted({names[unit] for unit in units if unit in names})


def await_restart(units):
    """Let restarted services answer health and in-flight native turns reconnect.

    Native turns retry a severed stream for only a few seconds, so the declared
    maintenance window must outlive the engine's cold start, not merely the
    ``systemctl restart`` call.
    """
    urls = dict(SERVICE_URLS)
    urls['cointos-scheduler@' + PROFILE + '.service'] = RURL
    urls['cointos@' + PROFILE + '.service'] = EURL
    for unit in units:
        url = urls.get(unit)
        if url:
            wait(url)
    if any(unit in urls for unit in units):
        time.sleep(SETTLE_SECONDS)


def start(targets=None):
    # A profile owns its file-backed configuration. Starting controllers does
    # not release an inhabitant's explicit pause/stop hold.
    if targets:
        units = _service_units(PROFILE, targets)
        _systemctl_user(['daemon-reload'])
        _systemctl_user(['start', *units])
        return {'profile': PROFILE, 'started': units}
    _systemctl_user(['daemon-reload'])
    for unit, url in zip(UNITS, (RURL, EURL)):
        _systemctl_user(['start', unit])
        wait(url)
    return {'profile': PROFILE, 'runtime': RURL, 'events': EURL}


def main():
    global PROFILE, RUNTIME, EVENTS, WORK, RURL, EURL, UNITS
    parser = argparse.ArgumentParser(prog='cointos', description='CointOS CLI: inspect, restart, notify, and view agents.')
    parser.add_argument('action', choices=[
        'start', 'restart', 'enable', 'health', 'notify', 'dashboard', 'logs',
        'status', 'replies', 'pause', 'resume', 'stop', 'tui', 'monitor',
        'handoff', 'rollback', 'transcript', 'log', 'checks', 'maintenance',
    ])
    parser.add_argument('targets', nargs='*', help='optional service targets (cointos|scheduler|inference|messenger|sidecar|all|<unit>.service) or notify text')
    parser.add_argument('--after', type=int, default=0)
    parser.add_argument('--json', action='store_true', help='print complete JSON output')
    parser.add_argument('--bot', default='default', help='configured bot name for cointos notify')
    parser.add_argument('--from', dest='sender', default='cointos-cli', help='sender label for cointos notify')
    parser.add_argument('--lines', type=int, default=50, help='number of journal lines for cointos logs')
    parser.add_argument('--format', choices=['text', 'markdown', 'json'], default='text', help='output format for transcript')
    parser.add_argument('--index', type=int, default=None, help='specific turn index for log')
    parser.add_argument('--limit', type=int, default=20, help='max turns for log')
    parser.add_argument('--popup', action='store_true', help='open a separate desktop terminal')
    parser.add_argument('--identity')
    parser.add_argument('--if-closed',action='store_true',help='open only when no viewer is already open')
    parser.add_argument('--job',help='view an ephemeral job by execution or origin handle')
    parser.add_argument('--viewer-registry',help=argparse.SUPPRESS)
    parser.add_argument('--viewer-ticket',help=argparse.SUPPRESS)
    parser.add_argument('--profile', default='cointel', help='installed profile name; default cointel')
    parser.add_argument('--once', action='store_true', help='print one monitor snapshot without a terminal UI')
    parser.add_argument('--seconds', type=int, help='approved maintenance duration in seconds')
    parser.add_argument('--reason', help='operator justification for approved maintenance')
    args = parser.parse_args()
    if args.action == 'maintenance':
        from .health_guardian import maintenance
        try:
            if not args.targets:
                raise ValueError('choose begin, status or end')
            record = maintenance(args.targets[0], args.profile, args.targets[1:], args.seconds, args.reason)
        except (ValueError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
        print(json.dumps(record))
        return
    if args.profile != 'trial':
        import re
        if not re.fullmatch('[A-Za-z0-9_-]+', args.profile):
            parser.error('invalid profile name')
        PROFILE = args.profile
        RUNTIME = HOME / '.local/state/cointos-scheduler' / PROFILE
        EVENTS = HOME / '.local/state/cointos' / PROFILE
        WORK = EVENTS / 'workspace'
        event_config = json.loads((HOME / '.config/cointos' / (PROFILE + '.json')).read_text())
        port = (HOME / '.config/cointos' / (PROFILE + '.env')).read_text().split('=', 1)[1].strip()
        RURL = event_config['scheduler_url']
        EURL = 'http://127.0.0.1:' + port
        UNITS = ['cointos-scheduler@' + PROFILE + '.service', 'cointos@' + PROFILE + '.service']
    args.identity = args.identity or ('watcher' if PROFILE == 'trial' else PROFILE)
    if args.action == 'restart':
        units = _service_units(PROFILE, args.targets)
        with restart_window(PROFILE, _restart_targets(units),
                            'cointos restart: ' + ', '.join(units)):
            _systemctl_user(['daemon-reload'])
            _systemctl_user(['restart', *units])
            await_restart(units)
        print(json.dumps({'restarted': units}, indent=2) if args.json else 'Restarted: ' + ', '.join(units))
        return
    if args.action == 'enable':
        units = _service_units(PROFILE, args.targets)
        _systemctl_user(['daemon-reload'])
        _systemctl_user(['enable', '--now', *units])
        print(json.dumps({'enabled': units}, indent=2) if args.json else 'Enabled & started: ' + ', '.join(units))
        return
    if args.action == 'health':
        report = _health_report(PROFILE)
        if args.json:
            print(json.dumps(report, indent=2))
            return
        print(f"{'SERVICE':<24} {'PID':>8} {'RSS MiB':>9}  STATUS")
        for r in report['services']:
            print(f"{r['service']:<24} {r['pid']:>8} {r['rss_mib']:>9.1f}  {r['status']}")
        print(f"\nHost: MemAvailable={report['mem_available_gib']} GiB | SwapUsed={report['swap_used_pct']}%")
        return
    if args.action == 'notify':
        text = ' '.join(args.targets).strip()
        if not text:
            parser.error('cointos notify requires a message')
        from . import health_sidecar
        res = health_sidecar.send_telegram(text, bot=args.bot, sender=args.sender)
        print(json.dumps(res, indent=2) if args.json else ('Sent.' if res.get('ok') else f"Queued/error: {res}"))
        return
    if args.action == 'dashboard':
        subprocess.run([str(HOME / '.local/bin/cointos-dashboard')], check=True)
        return
    if args.action == 'logs':
        units = _service_units(PROFILE, args.targets)
        cmd = ['journalctl', '--no-pager', '-n', str(args.lines)]
        for u in units:
            cmd += ['-u', u]
        subprocess.run(cmd, check=False)
        return
    if args.action in ('handoff', 'rollback'):
        from . import handoff
        config = json.loads((EVENTS / 'migration.json').read_text())
        print(json.dumps(getattr(handoff, 'transfer' if args.action == 'handoff' else 'rollback')(config, api), indent=2))
        return
    if args.action in ('tui','monitor'):
        from . import viewer_window
        from cointos_scheduler.viewer import attach
        import hashlib
        def resolve_job(job_id):
            try:
                return api('events', 'ephemera/' + job_id)
            except Exception:
                jobs=api('events','ephemera')
                job=next((item for item in jobs if item['id']==job_id or item.get('origin')==job_id),None)
                if job is None:raise ValueError('unknown job: '+job_id)
                while job.get('successor'):
                    job=next(item for item in jobs if item['id']==job['successor'])
                return job
        def selected():
            if args.job:
                return resolve_job(args.job)['id']
            identity=next((item for item in api('events','identities') if item['id']==args.identity),None)
            if identity is None:raise ValueError('unknown identity: '+args.identity)
            return identity['instance']
        if args.job:
            job=resolve_job(args.job)
            handle=job['id']
            key=job.get('origin',handle)
            job_name=job.get('name')
            job_title=job.get('title')
            title=f'{job_name} — {job_title}' if job_name and job_title else (job_title or job_name or ('Ephemera-'+key[-8:]))
        else:
            handle=selected()
            key=args.identity
            title=args.identity[:1].upper()+args.identity[1:]
        registry=Path(args.viewer_registry) if args.viewer_registry else EVENTS/'viewers'/(hashlib.sha256(key.encode()).hexdigest()+'.json')
        if args.popup:
            command=[sys.executable,'-m','cointos.trial',args.action,'--identity',args.identity,'--profile',PROFILE]
            if args.job:command+=['--job',args.job]
            viewer_window.popup(registry,title,command,args.action,if_closed=args.if_closed)
            return
        with viewer_window.claim(registry,args.viewer_ticket,title,args.action) as owned:
            if not owned:return
            if args.action=='tui':attach(RUNTIME,handle,resolve=selected)
            else:
                from .monitor import run
                run(api,once=args.once,label=title)
        return
    if args.popup:parser.error('--popup is available for tui or monitor')
    if args.action == 'start':
        result = start(args.targets)
        if not args.json and 'started' in result:
            print('Started: ' + ', '.join(result['started']))
            return
    elif args.action == 'status':
        identities = [{key: item.get(key) for key in ('id', 'state', 'station', 'instance')}
                      for item in api('events', 'identities')]
        sources = api('events', 'source_status')
        raw_instances = api('runtime', 'instances')
        inst_counts = {}
        active_instances = []
        for item in raw_instances:
            st = item.get('state') or 'unknown'
            inst_counts[st] = inst_counts.get(st, 0) + 1
            if st not in ('complete', 'completed', 'deleted', 'stopped', 'cancelled'):
                active_instances.append({key: item.get(key) for key in ('id', 'state', 'session', 'pid')})
        raw_deliveries = api('events', 'deliveries')
        deliv_counts = {}
        recent_issues = []
        for item in raw_deliveries:
            st = item.get('status') or 'unknown'
            deliv_counts[st] = deliv_counts.get(st, 0) + 1
            if st != 'accepted' or item.get('error'):
                recent_issues.append({key: item.get(key) for key in ('event', 'target', 'status', 'error')})
        result = {
            'identities': identities,
            'sources': sources,
            'instances': {'counts': inst_counts, 'active': active_instances[:25]},
            'deliveries': {'total': len(raw_deliveries), 'counts': deliv_counts, 'issues': recent_issues[-10:]},
        }
        if not args.json:
            print('Identities:')
            for it in identities:
                print(f"  {it['id']}: {it['state']} (station={it['station']}, instance={it['instance']})")
            print(f"Instances: {inst_counts} (active shown: {len(active_instances[:25])}/{len(active_instances)})")
            for inst in active_instances[:25]:
                print(f"  {inst['id']}: {inst['state']} (pid={inst['pid']})")
            src_errors = {k: v for k, v in (sources.items() if isinstance(sources, dict) else []) if isinstance(v, dict) and v.get('error')}
            print(f"Sources: {len(sources) if isinstance(sources, (dict, list)) else 0} total, {len(src_errors)} with errors")
            for k, v in list(src_errors.items())[:10]:
                print(f"  {k}: {v.get('error')}")
            print(f"Deliveries: {len(raw_deliveries)} total ({deliv_counts})")
            if recent_issues:
                print(f"Recent delivery issues (last {min(len(recent_issues), 10)}):")
                for iss in recent_issues[-10:]:
                    print(f"  {iss['target']} [{iss['status']}] {iss.get('error') or ''}")
            return
    elif args.action == 'replies':
        result = api('events', 'events?stream=user.messages&after=' + str(args.after))
    elif args.action in ('pause', 'resume'):
        result = api('events', 'identities/' + args.identity + '/' + args.action, {})
    elif args.action == 'checks':
        result = api('events', 'checks')
    elif args.action in ('transcript', 'log'):
        from . import transcript_cli
        ident_obj = next((item for item in api('events', 'identities') if item['id'] == args.identity), None)
        handle = args.job or (ident_obj['instance'] if ident_obj else None)
        if not handle:
            raise ValueError('unknown identity or job')
        data = api('runtime', f'instances/{handle}/transcript')
        messages = (data.get('data') or data).get('messages', []) if isinstance(data, dict) else data
        if args.action == 'transcript':
            print(transcript_cli.format_transcript(messages, fmt='json' if args.json else args.format))
        else:
            print(transcript_cli.format_turn_log(messages, index=args.index, limit=args.limit))
        return
    else:
        if args.targets and args.targets != ['all']:
            units = _service_units(PROFILE, args.targets)
            _systemctl_user(['stop', *units])
            result = {'stopped': units, 'state_retained': True}
            if not args.json:
                print('Stopped: ' + ', '.join(units))
                return
        else:
            # Explicitly stop all trial executions before stopping their controllers.
            _systemctl_user(['stop', UNITS[1]])
            try:
                for instance in api('runtime', 'instances'):
                    if instance['state'] != 'deleted':
                        api('runtime', 'instances/' + instance['id'] + '/stop', {})
            except Exception:
                pass
            _systemctl_user(['stop', UNITS[0]])
            stopped = list(UNITS)
            if args.targets == ['all']:
                extra = _service_units(PROFILE, ['messenger', 'sidecar', 'inference'])
                _systemctl_user(['stop', *extra])
                stopped.extend(extra)
            result = {'stopped': stopped, 'state_retained': True}
            if not args.json:
                print('Stopped: ' + ', '.join(stopped))
                return
    if args.action == 'replies' and not args.json:
        if not result:
            print('No replies yet.')
        for event in result:
            print('[' + str(event['seq']) + '] ' + event['publisher'] + ': ' + event['payload']['text'])
    else:
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
