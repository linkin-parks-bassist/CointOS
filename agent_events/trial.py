"""View and control installed agent profiles through public APIs and user services."""
import argparse
import json
from pathlib import Path
import sys
import subprocess
import time
import urllib.request
from agent_runtime.client import call

HOME = Path.home()
RUNTIME = HOME / '.local/state/agent-runtime/trial'
EVENTS = HOME / '.local/state/agent-events/trial'
WORK = EVENTS / 'workspace'
RURL, EURL = 'http://127.0.0.1:4210', 'http://127.0.0.1:4220'
UNITS = ['agent-runtime-trial.service', 'agent-events-trial.service']
PROFILE = 'trial'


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


def start():
    # A profile owns its file-backed configuration. Starting controllers does
    # not release an inhabitant's explicit pause/stop hold.
    for unit, url in zip(UNITS, (RURL, EURL)):
        subprocess.run(['systemctl', '--user', 'start', unit], check=True)
        wait(url)
    return {'profile': PROFILE, 'runtime': RURL, 'events': EURL}


def main():
    global PROFILE, RUNTIME, EVENTS, WORK, RURL, EURL, UNITS
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start', 'status', 'replies', 'pause', 'resume', 'stop', 'tui', 'monitor', 'handoff', 'rollback', 'transcript', 'log', 'checks'])
    parser.add_argument('--after', type=int, default=0)
    parser.add_argument('--json', action='store_true', help='print complete reply envelopes')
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
    args = parser.parse_args()
    if args.profile != 'trial':
        import re
        if not re.fullmatch('[A-Za-z0-9_-]+', args.profile):
            parser.error('invalid profile name')
        PROFILE = args.profile
        RUNTIME = HOME / '.local/state/agent-runtime' / PROFILE
        EVENTS = HOME / '.local/state/agent-events' / PROFILE
        WORK = EVENTS / 'workspace'
        event_config = json.loads((HOME / '.config/agent-events' / (PROFILE + '.json')).read_text())
        port = (HOME / '.config/agent-events' / (PROFILE + '.env')).read_text().split('=', 1)[1].strip()
        RURL = event_config['runtime_url']
        EURL = 'http://127.0.0.1:' + port
        UNITS = ['agent-runtime@' + PROFILE + '.service', 'agent-events@' + PROFILE + '.service']
    args.identity = args.identity or ('watcher' if PROFILE == 'trial' else PROFILE)
    if args.action in ('handoff', 'rollback'):
        from . import handoff
        config = json.loads((EVENTS / 'migration.json').read_text())
        print(json.dumps(getattr(handoff, 'transfer' if args.action == 'handoff' else 'rollback')(config, api), indent=2))
        return
    if args.action in ('tui','monitor'):
        from . import viewer_window
        from agent_runtime.viewer import attach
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
            command=[sys.executable,'-m','agent_events.trial',args.action,'--identity',args.identity,'--profile',PROFILE]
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
        result = start()
    elif args.action == 'status':
        result = {'identities': [{key: item.get(key) for key in ('id', 'state', 'station', 'instance')}
                for item in api('events', 'identities')], 'sources': api('events', 'source_status'),
            'instances': [{key: item.get(key) for key in ('id', 'state', 'session', 'pid')}
                for item in api('runtime', 'instances')], 'deliveries': [{key: item.get(key) for key in ('event', 'target', 'status', 'error')}
                for item in api('events', 'deliveries')]}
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
        # Explicitly stop all trial executions before stopping their controllers.
        subprocess.run(['systemctl', '--user', 'stop', UNITS[1]], check=True)
        for instance in api('runtime', 'instances'):
            if instance['state'] != 'deleted':
                api('runtime', 'instances/' + instance['id'] + '/stop', {})
        subprocess.run(['systemctl', '--user', 'stop', UNITS[0]], check=True)
        result = {'stopped': UNITS, 'state_retained': True}
    if args.action == 'replies' and not args.json:
        if not result:
            print('No replies yet.')
        for event in result:
            print('[' + str(event['seq']) + '] ' + event['publisher'] + ': ' + event['payload']['text'])
    else:
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
