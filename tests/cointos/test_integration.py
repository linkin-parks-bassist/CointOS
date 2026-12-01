"""Native OpenCode/tool execution with scripted upstream responses, not model-judgment evidence."""
import pytest
import asyncio
import contextlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import web
from cointos_scheduler import service as runtime_service, store as runtime_store
from cointos import service, storage as dbs
from tests.cointos.test_events import start, seed_global_procedure

pytestmark = pytest.mark.slow


class NativePipeline(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless((Path.home() / '.opencode/bin/opencode').is_file(), 'native OpenCode unavailable')
    async def test_tool_publication_ephemeral_evaluation_target_wake_and_message(self):
        with tempfile.TemporaryDirectory(prefix='cointos-native-') as directory:
            root = Path(directory)
            workspace = root / 'workspace'
            workspace.mkdir()
            (workspace / 'report.txt').write_text('Review required: inspect the generated fixture.\n')
            global_dir = workspace / 'global'
            global_dir.mkdir()
            (global_dir / '.knowledge').mkdir()
            seed_global_procedure(global_dir / '.knowledge')
            calls = []
            async def upstream(request):
                body = await request.json()
                calls.append(body)
                messages = body['messages']
                text = json.dumps(messages)
                tool_replies = any(item.get('role') == 'tool' for item in messages)
                code = None
                if not tool_replies and 'emitter-fixture' in text:
                    code = 'const memory = await tools["knowledgetrees"].read({address:"local:where/am/i.md"}); if (!JSON.stringify(memory).includes("publisher")) throw new Error("wrong personal tree"); return await tools["cointos"].emit_event({stream:"candidates", type:"report.changed", payload:{path:' + json.dumps(str(workspace / 'report.txt')) + '}, id:"native-emission"})'
                elif not tool_replies and 'Evaluate whether the following plain-English' in text:
                    code = 'const parent = await tools["knowledgetrees"].read({address:"parent:where/am/i.md"}); if (!JSON.stringify(parent).includes("reviewer")) throw new Error("wrong parent tree"); return await tools["cointos"].report_evaluation({outcome:"confirmed", evidence:[{path:' + json.dumps(str(workspace / 'report.txt')) + ',quote:"Review required"}], finding:"Generated fixture needs review"})'
                if code:
                    names = [tool['function']['name'] for tool in body.get('tools', [])]
                    if 'execute' not in names:
                        return web.json_response({'error': {'message': 'native execute tool not exposed: ' + ','.join(names)}}, status=400)
                    delta = {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'call_native', 'type': 'function',
                        'function': {'name': 'execute', 'arguments': json.dumps({'code': code})}}]}
                    finish = 'tool_calls'
                else:
                    delta, finish = {'role': 'assistant', 'content': 'Native pipeline fixture complete.'}, 'stop'
                chunk = {'id': 'chatcmpl-fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'fixture',
                         'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
                end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]}
                return web.Response(text='data: ' + json.dumps(chunk) + '\n\ndata: ' + json.dumps(end) + '\n\ndata: [DONE]\n\n', content_type='text/event-stream')
            upstream_app = web.Application()
            upstream_app.router.add_post('/v1/chat/completions', upstream)
            upstream_runner, upstream_url = await start(upstream_app)
            runtime_config = {'poll_seconds': .05, 'backends': {'fixture': {'mode': 'request', 'location': 'hosted',
                'url': upstream_url + '/v1', 'model': 'fixture', 'context': 32768, 'output': 2048}}}
            runtime_app = runtime_service.application(root / 'runtime', runtime_config, 'http://placeholder')
            runtime_runner, scheduler_url = await start(runtime_app)
            runtime_app['service']['url'] = scheduler_url
            runtime_store.atomic_json(root / 'runtime/controller.json', {'url': scheduler_url, 'config': runtime_app['service']['config']})
            events_app = service.application(root / 'events', {'poll_seconds': .05, 'scheduler_url': scheduler_url,
                'scheduler_token_file': str(root / 'runtime/token'), 'global_tree': str(global_dir / '.knowledge')}, 'http://placeholder')
            event_runner, event_url = await start(events_app)
            events_app['service']['url'] = event_url
            state = events_app['service']
            try:
                # Every KT registration made by generated identity setup remains in this fixture.
                sources = [str(Path(__file__).resolve().parents[2]), str(Path(runtime_service.__file__).resolve().parents[1])]
                with patch.dict(os.environ, {'KT_CONFIG': str(workspace / 'kt-roots.json'), 'PYTHONPATH': os.pathsep.join(sources)}):
                    service.save_object(state, 'stations', {'id': 'fixture', 'directory': str(workspace), 'tools': ['read']})
                    for stream in ('start', 'candidates', 'findings'):
                        service.save_object(state, 'streams', {'id': stream})
                    for name in ('publisher', 'reviewer'):
                        await service.identity_create(state, {'id': name, 'station': 'fixture', 'backend': 'fixture', 'context': name,
                            'event_history': {'max_events': 20, 'trim_events': 7, 'include': [{'stream': 'start'}, {'stream': 'findings'}]}})
                    for subscription in [
                        {'id': 'start', 'stream': 'start', 'target': 'publisher'},
                        {'id': 'evaluate', 'stream': 'candidates', 'target': 'reviewer', 'condition': 'Does the generated report need review?', 'evaluator_backend':'fixture', 'result_stream': 'findings'},
                        {'id': 'wake', 'stream': 'findings', 'target': 'reviewer'}]:
                        service.save_object(state, 'subscriptions', subscription)
                    service.publish(state, {'id': 'native-start', 'stream': 'start', 'type': 'test.started', 'payload': {'intent': 'emitter-fixture'}})
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline:
                        with contextlib.closing(dbs.connect(state['root'])) as db:
                            findings = dbs.events(db, 'findings')
                            deliveries = [dict(row) for row in db.execute('SELECT * FROM deliveries')]
                        if findings and any(row['subscription'] == 'wake' and row['status'] == 'accepted' for row in deliveries):
                            break
                        await asyncio.sleep(.1)
                    else:
                        debug = []
                        for file in (root / 'runtime/instances').glob('*/*.log'):
                            debug.append(str(file) + '\n' + file.read_text(errors='replace')[-3500:])
                        tool_results = [m for call in calls for m in call['messages'] if m.get('role') == 'tool']
                        self.fail('native pipeline did not reach target\n' + '\n'.join(debug) + '\nCalls=' + str(len(calls)) + '\nGenerated tool results=' + json.dumps(tool_results))
                    self.assertEqual(len(findings), 1)
                    with contextlib.closing(dbs.connect(state['root'])) as db:
                        candidates = dbs.events(db, 'candidates')
                        evaluations = dbs.objects(db, 'evaluations')
                    self.assertEqual(candidates[0]['publisher'], 'publisher')
                    self.assertEqual(evaluations[0]['outcome'], 'confirmed')
                    self.assertEqual(findings[0]['payload']['evidence'][0]['quote'], 'Review required')
                    # Same addressed-message path is wired into the existing reviewer session.
                    actor = {'execution': service.execution(state, 'identity:publisher'), 'identity': 'publisher', 'ephemeral': False}
                    message = await service.tool(state, actor, 'send_message', {'to': 'reviewer', 'text': 'Native message fixture', 'id': 'native-message'})
                    self.assertEqual(message['publisher'], 'publisher')
                    self.assertEqual(message['stream'], 'agent.messages')
                    reviewer = service.execution(state, 'identity:reviewer')
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                            admitted = [record for record in runtime_store.all_records(db, 'requests')
                                if record['instance'] == reviewer and record.get('mode') == 'inject' and record['state'] in ('running','complete')]
                        if admitted and any('Native message fixture' in json.dumps(call['messages']) for call in calls):
                            break
                        await asyncio.sleep(.05)
                    else:
                        self.fail('native message was not admitted and observed by provider')
            finally:
                await event_runner.cleanup()
                with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                    instances = runtime_store.all_records(db, 'instances')
                for instance in instances:
                    await runtime_service.control(runtime_app['service'], instance['id'], 'delete')
                await runtime_runner.cleanup()
                await upstream_runner.cleanup()
                await asyncio.sleep(.1)
