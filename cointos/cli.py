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
    args = parser.parse_args()
    if args.command == 'serve':
        web.run_app(application(args.root, json.loads(args.config.read_text()), f'http://{args.host}:{args.port}'),
                    host=args.host, port=args.port, print=None,
                    shutdown_timeout=SHUTDOWN_TIMEOUT_SECONDS)
    else:
        print(json.dumps(call(args.url, args.token_file.read_text().strip(), args.action,
                              json.loads(args.json) if args.json else None), indent=2))


if __name__ == '__main__':
    main()
