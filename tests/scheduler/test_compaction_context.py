import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from aiohttp import ClientSession
from cointos_scheduler import context, control_socket, model, service, worker
from tests.scheduler.test_runtime import start


class CompactedProjection(unittest.TestCase):
    def test_summary_uses_inherited_events_without_requiring_original_prompt(self):
        request={'id':'generated','text':'original prompt removed by compaction',
                 'context':{'version':1,'instructions':'persistent persona','history':[{'role':'user','content':'retained event'}]}}
        body={'messages':[{'role':'system','content':'Native summary task'}, {'role':'user','content':'native working transcript'}], 'runtime_purpose':'compaction'}
        result=context.for_compaction(body,request)
        self.assertEqual(result['messages'][0],body['messages'][0])
        self.assertEqual(result['messages'][-1],body['messages'][-1])
        self.assertIn('retained event',result['messages'][1]['content'])
        self.assertIn('persistent persona',result['messages'][1]['content'])
        tools=[{'role':'assistant','tool_calls':[{'id':'completed'}]}, {'role':'tool','tool_call_id':'completed','content':'accepted effect'}]
        native={'messages':[{'role':'system','content':'native harness'}, {'role':'user','content':'native summary'}, *tools]}
        projected=context.after_compaction(native,request)
        self.assertEqual(projected['messages'][-2:],tools)
        self.assertEqual(projected['messages'][2]['content'],'native summary')
        self.assertNotIn('retained event',str(projected['messages']))

    def test_native_compaction_model_has_explicit_private_purpose(self):
        value=worker.settings({'backend':'generated','station':{'directory':'/generated','tools':[]}},'http://generated','generated',
                              {'backends':{'generated':{}}})
        self.assertEqual(value['agents']['compaction']['model'],'runtime/compaction')
        self.assertEqual(value['providers']['runtime']['models']['compaction']['body'],{'runtime_purpose':'compaction'})


class CompactionResidentRelease(unittest.IsolatedAsyncioTestCase):
    async def test_compaction_releases_resident_after_completion_and_failure_only(self):
        patcher = mock.patch.object(service, 'ensure_worker')
        patcher.start()
        self.addCleanup(patcher.stop)
        with tempfile.TemporaryDirectory(prefix='compaction-release-') as temporary:
            root = Path(temporary)
            work = root / 'work'
            work.mkdir()
            config = {
                'poll_seconds': 0.02,
                'backends': {
                    'local': {
                        'mode': 'step',
                        'location': 'local',
                        'adapter': 'cointos_scheduler.control_socket',
                        'url': 'http://127.0.0.1:1',
                        'namespace': 'testns',
                        'model': 'fixture-local',
                        'context': 131072,
                        'output': 1024,
                    }
                },
            }
            app = service.application(root / 'state', config, 'http://placeholder')
            runner, url = await start(app)
            app['service']['url'] = url
            try:
                service.create(app['service'], {
                    'id': 'agent-1', 'backend': 'local',
                    'station': {'directory': str(work), 'tools': []},
                })
                released = []
                step_calls = []

                def fake_step(cfg, owner_id, body, state):
                    step_calls.append((owner_id, body.get('runtime_purpose')))
                    if body.get('messages', [{}])[-1].get('content') == 'trigger-fail':
                        raise model.ContextLengthExceededError('too long')
                    chunk = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'model': cfg['model'],
                             'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}
                    return {'state': {'done': True}, 'done': True,
                            'chunks': ['data: ' + json.dumps(chunk) + '\n\n', 'data: [DONE]\n\n']}

                def fake_release(cfg, ident):
                    released.append(ident)

                headers = {
                    'Authorization': 'Bearer ' + service.instance_token(app['service'], 'agent-1'),
                }
                with mock.patch.object(control_socket, 'step', side_effect=fake_step), \
                     mock.patch.object(control_socket, 'release', side_effect=fake_release):
                    async with ClientSession() as client:
                        # 1. Normal generation must NOT release primary owner.
                        async with client.post(url + '/v1/chat/completions', headers=headers, json={
                            'stream': True, 'messages': [{'role': 'user', 'content': 'normal turn'}],
                        }) as resp:
                            self.assertEqual(resp.status, 200)
                            await resp.read()
                        self.assertEqual(released, [])

                        # 2. Compaction success MUST release :client:compaction resident.
                        async with client.post(url + '/v1/chat/completions', headers=headers, json={
                            'stream': True, 'runtime_purpose': 'compaction',
                            'messages': [{'role': 'user', 'content': 'compact me'}],
                        }) as resp:
                            self.assertEqual(resp.status, 200)
                            await resp.read()
                        async def released_count(count):
                            # Release runs in the handler's finally, after the body is flushed.
                            for _ in range(500):
                                if len(released) >= count:return
                                await asyncio.sleep(0.001)
                        await released_count(1)
                        self.assertEqual(released, ['agent-1:client:compaction'])

                        # 3. Compaction failure MUST also release :client:compaction resident.
                        async with client.post(url + '/v1/chat/completions', headers=headers, json={
                            'stream': True, 'runtime_purpose': 'compaction',
                            'messages': [{'role': 'user', 'content': 'trigger-fail'}],
                        }) as resp:
                            self.assertEqual(resp.status, 400)
                            await resp.read()
                        await released_count(2)
                        self.assertEqual(released, ['agent-1:client:compaction', 'agent-1:client:compaction'])
            finally:
                await runner.cleanup()
