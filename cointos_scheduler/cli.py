"""Run a standalone controller or issue commands through its public API."""
import argparse
import json
from pathlib import Path
from aiohttp import web
from . import client, service


def main():
    parser = argparse.ArgumentParser(prog='cointos-scheduler')
    sub = parser.add_subparsers(dest='command', required=True)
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
    attach = sub.add_parser('attach', help='open the existing native session in this terminal')
    attach.add_argument('instance')
    attach.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'serve':
        config = json.loads(args.config.read_text())
        app = service.application(args.root, config, f'http://{args.host}:{args.port}')
        web.run_app(app, host=args.host, port=args.port, print=None)
    elif args.command == 'attach':
        from .viewer import attach
        attach(args.root, args.instance)
    else:
        result = client.call(args.url, args.token_file.read_text().strip(), args.action, json.loads(args.json) if args.json else None)
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
