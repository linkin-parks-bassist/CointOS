"""Run a standalone controller or issue commands through its public API."""
import argparse
import json
from pathlib import Path
from aiohttp import web
from . import backend_profiles, client, retention, service


def main():
    parser = argparse.ArgumentParser(prog='cointos-scheduler')
    sub = parser.add_subparsers(dest='command', required=True)
    profiles = sub.add_parser('profiles', help='preview local step profiles before dashboard overrides')
    profiles.add_argument('--config', type=Path, required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--root', type=Path, required=True)
    serve.add_argument('--config', type=Path, required=True)
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=4210)
    call = sub.add_parser('call')
    call.add_argument('action')
    call.add_argument('--url', default='http://127.0.0.1:4210')
    call.add_argument('--token-file', type=Path, required=True)
    call.add_argument('--json')
    bg = sub.add_parser('background', help='manage idle-only host commands (checkpoint before eviction)')
    bg.add_argument('--root', type=Path, required=True, help='scheduler state root for URL and token')
    actions = bg.add_subparsers(dest='action', required=True)
    submit = actions.add_parser('submit')
    submit.add_argument('--priority', type=float)
    submit.add_argument('--id')
    submit.add_argument('argv', nargs=argparse.REMAINDER)
    actions.add_parser('list')
    actions.add_parser('stop').add_argument('id')
    attach = sub.add_parser('attach', help='open the existing native session in this terminal')
    attach.add_argument('instance')
    attach.add_argument('--root', type=Path, required=True)
    prune = sub.add_parser('prune', help='reclaim terminal instance scratch and/or disposable scheduler DB rows')
    prune.add_argument('--root', type=Path, required=True)
    prune.add_argument('--grace-seconds', type=float, default=retention.DEFAULT_GRACE_SECONDS)
    prune.add_argument('--db', action='store_true', help='also prune disposable rows from state.sqlite3')
    prune.add_argument('--vacuum', action='store_true', help='VACUUM and truncate WAL after --db pruning')
    prune.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if args.command == 'profiles':
        print(json.dumps(backend_profiles.preview(args.config), indent=2, sort_keys=True))
    elif args.command == 'serve':
        config = backend_profiles.load(args.config)
        app = service.application(args.root, config, f'http://{args.host}:{args.port}')
        web.run_app(app, host=args.host, port=args.port, print=None)
    elif args.command == 'background':
        url = json.loads((args.root / 'controller.json').read_text())['url']
        token = (args.root / 'token').read_text().strip()
        path, body = 'background', None
        if args.action == 'submit':
            argv = args.argv[1:] if args.argv[:1] == ['--'] else args.argv
            if not argv:
                parser.error('submit requires -- COMMAND [ARGS ...]')
            body = {'argv': argv, 'cwd': str(Path.cwd())}
            if args.priority is not None:
                body['priority'] = args.priority
            if args.id is not None:
                body['id'] = args.id
        elif args.action == 'stop':
            path, body = f'background/{args.id}/stop', {}
        try:
            print(json.dumps(client.call(url, token, path, body), indent=2))
        except ValueError as error:
            parser.error(str(error))
    elif args.command == 'attach':
        from .viewer import attach
        attach(args.root, args.instance)
    elif args.command == 'prune':
        out = retention.prune_terminal_workspaces(
            args.root, grace_seconds=args.grace_seconds, apply=not args.dry_run)
        if args.db:
            out = {
                'workspaces': out,
                'db': retention.prune_scheduler_db_all(
                    args.root, apply=not args.dry_run, vacuum=args.vacuum),
            }
        print(json.dumps(out, indent=2))
    else:
        result = client.call(args.url, args.token_file.read_text().strip(), args.action, json.loads(args.json) if args.json else None)
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
