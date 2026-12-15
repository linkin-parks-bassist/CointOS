import argparse
import json
from pathlib import Path
from aiohttp import web
from cointos_scheduler.client import call
from .service import application

# The health sidecar calls a missing listener an outage after 60s, and systemd
# SIGKILLs a stop after 90s. A restart must never spend that window waiting for
# parked SSE relays, so bound graceful shutdown well under both.
SHUTDOWN_TIMEOUT_SECONDS = 5.0


def main():
    parser = argparse.ArgumentParser(prog='cointos')
    commands = parser.add_subparsers(dest='command', required=True)
    serve = commands.add_parser('serve')
    serve.add_argument('--root', type=Path, required=True)
    serve.add_argument('--config', type=Path, required=True)
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=4220)
    command = commands.add_parser('call')
    command.add_argument('action')
    command.add_argument('--json')
    command.add_argument('--url', default='http://127.0.0.1:4220')
    command.add_argument('--token-file', type=Path, required=True)
    for verb in ('pause', 'resume'):
        sub = commands.add_parser(verb, help=f'{verb.capitalize()} a persistent identity or ephemeral job.')
        sub.add_argument('target', help='Identity ID or (with --ephemeral) ephemeral job ID/name.')
        sub.add_argument('--ephemeral', action='store_true', help='Target an ephemeral job instead of a persistent identity.')
        if verb == 'pause':
            sub.add_argument('--hereditary', action='store_true',
                             help='Also pause all active descendants until this target resumes (preserves pre-existing independent child holds).')
        sub.add_argument('--id', dest='operation', help='Optional stable operation ID for idempotent retries.')
        sub.add_argument('--url', default='http://127.0.0.1:4222')
        sub.add_argument('--token-file', type=Path, default=Path.home() / '.local/state/cointos/cointel/token')
    args = parser.parse_args()
    if args.command == 'serve':
        config = json.loads(args.config.read_text())
        path = str(args.root / 'chat.sock') if config.get('chat_preview') else None
        web.run_app(application(args.root, config, f'http://{args.host}:{args.port}'), path=path,
                    host=args.host, port=args.port, print=None,
                    shutdown_timeout=SHUTDOWN_TIMEOUT_SECONDS)
    elif args.command in ('pause', 'resume'):
        prefix = 'ephemera' if args.ephemeral else 'identities'
        payload = {}
        if args.operation:
            payload['id'] = args.operation
        if args.command == 'pause' and args.hereditary:
            payload['hereditary'] = True
        print(json.dumps(call(args.url, args.token_file.read_text().strip(),
                              f'{prefix}/{args.target}/{args.command}', payload), indent=2))
    else:
        print(json.dumps(call(args.url, args.token_file.read_text().strip(), args.action,
                              json.loads(args.json) if args.json else None), indent=2))


if __name__ == '__main__':
    main()
