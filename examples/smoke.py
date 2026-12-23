#!/usr/bin/env python3
"""Opt-in native runner smoke against a caller-selected OpenAI-compatible endpoint.

Only generated workspace/request content is used. It leaves its evidence in the
chosen root and explicitly deletes its worker; no CointOS controls are called.
"""
import argparse
import asyncio
import contextlib
import json
from pathlib import Path
import time

from aiohttp import web
from cointos_scheduler import lifecycle_push, service, store


async def run(args):
    root = args.root.expanduser().resolve()
    workspace = root / 'workspace'
    workspace.mkdir(parents=True, exist_ok=True)
    config = {'backends': {'selected': {'mode': 'request', 'location': args.location,
        'url': args.endpoint, 'model': args.model, 'context': 131072, 'output': 32768}}, 'poll_seconds': .1}
    if args.api_key_env:
        config['backends']['selected']['api_key_env'] = args.api_key_env
    app = service.application(root / 'state', config, 'http://placeholder')
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    url = 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])
    app['service']['url'] = url
    store.atomic_json(root / 'state/controller.json', {'url': url, 'config': app['service']['config']})
    instance = 'smoke_' + str(time.time_ns())
    request_id = 'request_' + instance
    started = time.time()
    try:
        service.create(app['service'], {'id': instance, 'backend': 'selected',
            'station': {'directory': str(workspace), 'tools': []}})
        service.submit(app['service'], instance, {'id': request_id,
            'text': 'This is an authorized generated-content smoke test. Reply exactly: cointos-scheduler-native-smoke. Do not use any tools.'})
        watcher = lifecycle_push.get_watcher(app['service'])
        dirty = watcher.subscribe()
        try:
            with contextlib.closing(store.reader(root / 'state')) as db:
                while True:
                    dirty.clear()
                    request = store.require(db, 'requests', request_id)
                    agent = store.require_instance_metadata(db, instance)
                    if request['state'] in ('complete', 'interrupted', 'failed', 'cancelled') or agent['state'] == 'failed':
                        output = store.events(db, instance)
                        break
                    await dirty.wait()
        finally:
            watcher.unsubscribe(dirty)
        text = json.dumps(output)
        report = {'request_state': request['state'], 'instance_state': agent['state'],
                  'elapsed_seconds': round(time.time()-started,2), 'marker_in_output': 'cointos-scheduler-native-smoke' in text,
                  'endpoint': args.endpoint, 'model': args.model,
                  'scope': 'Assisted native OpenCode + real provider, generated content, no station tools.'}
        store.atomic_json(root / 'summary.json', report)
        print(json.dumps(report, indent=2))
        if request['state'] != 'complete' or not report['marker_in_output']:
            raise RuntimeError('native smoke did not verify the expected output; inspect retained logs')
    finally:
        await service.control(app['service'], instance, 'delete')
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--endpoint', required=True, help='OpenAI-compatible base URL including /v1')
    parser.add_argument('--model', required=True)
    parser.add_argument('--location', choices=['local', 'hosted'], required=True)
    parser.add_argument('--api-key-env')
    asyncio.run(run(parser.parse_args()))


if __name__ == '__main__':
    main()
