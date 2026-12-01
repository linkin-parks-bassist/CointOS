import asyncio
import contextlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aiohttp import ClientSession, web
from cointos_scheduler import client, model, service, store, worker


async def start_server(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, 'http://127.0.0.1:' + str(port)


class LifecyclePolicyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.config = {
            'poll_seconds': 0.005,
            'backends': {
                'hosted': {
                    'mode': 'request',
                    'location': 'hosted',
                    'model': 'fixture-hosted',
                    'url': 'http://127.0.0.1:1/v1'
                },
                'local': {
                    'mode': 'request',
                    'location': 'local',
                    'model': 'fixture-local',
                    'url': 'http://127.0.0.1:1/v1'
                }
            }
        }
        self.worker_patch = patch.object(service, 'ensure_worker')
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)
        self.app = service.application(self.root / 'state', self.config, 'http://placeholder')
        self.runner, self.url = await start_server(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}

    async def call(self, path, body=None, headers=None):
        async with self.http.request('POST' if body is not None else 'GET', self.url + path,
                                     json=body, headers=headers or self.headers) as response:
            return response.status, await response.json()

    async def test_control_receipts_resume_once_and_preserve_stopped_work(self):
        _,instance=await self.call('/instances',{'id':'controlled','backend':'local','station':{'directory':str(self.work),'tools':[]}})
        await self.call('/instances/controlled/inputs',{'id':'queued','text':'Generated unfinished work'})
        _,stopped=await self.call('/instances/controlled/control',{'id':'stop-1','action':'stop'})
        self.assertEqual(stopped['status']['phase'],'stopped')
        _,resumed=await self.call('/instances/controlled/control',{'id':'resume-1','action':'resume'})
        generation=resumed['status']['instance']['generation']
        self.assertEqual(resumed['status']['phase'],'queued')
        self.assertFalse(resumed['status']['requests'][0]['recovery'])
        _,replayed=await self.call('/instances/controlled/control',{'id':'resume-1','action':'resume'})
        self.assertEqual(replayed['status']['instance']['generation'],generation)
        status,_=await self.call('/instances/controlled/control',{'id':'resume-1','action':'pause'})
        self.assertEqual(status,400)

    async def test_ordered_commands_refuse_late_old_action_and_stale_worker_start(self):
        _,instance=await self.call('/instances',{'id':'ordered','backend':'local','station':{'directory':str(self.work),'tools':[]}})
        await self.call('/instances/ordered/inputs',{'id':'pending','text':'Generated queued work'})
        await self.call('/instances/ordered/control',{'id':'new','action':'resume','authority':'generated','sequence':2})
        status,_=await self.call('/instances/ordered/control',{'id':'late-old','action':'pause','authority':'generated','sequence':1})
        self.assertEqual(status,400)
        _,observed=await self.call('/instances/ordered/status');self.assertEqual(observed['phase'],'queued')
        await self.call('/instances/ordered/control',{'id':'stop','action':'stop','authority':'generated','sequence':3})
        with store.transaction(self.root/'state') as db:
            receipt=store.require(db,'commands','stop');receipt['state']='applying';store.put(db,'commands','stop',receipt)
        await self.call('/instances/ordered/control',{'id':'restart','action':'resume','authority':'generated','sequence':4})
        await self.call('/instances/ordered/control',{'id':'stop','action':'stop','authority':'generated','sequence':3})
        _,observed=await self.call('/instances/ordered/status');self.assertEqual(observed['phase'],'queued')
        await self.call('/instances/ordered/stop',{})
        # A stale caller cannot start a worker after the authoritative stop.
        real_ensure=self.worker_patch.temp_original
        with patch('cointos_scheduler.service.subprocess.Popen') as launch:
            real_ensure(self.app['service'],instance);launch.assert_not_called()
        with patch('cointos_scheduler.worker.launch') as launch:
            worker.work(self.root/'state','ordered');launch.assert_not_called()

    async def test_compaction_defaults_and_local_only_disable(self):
        # 1. capabilities advertises lifecycle_policy: 1
        status, caps = await self.call('/capabilities')
        self.assertEqual(status, 200)
        self.assertEqual(caps.get('lifecycle_policy'), 1)

        # 2. hosted backend refuses compaction=False
        status, res = await self.call('/instances', {
            'id': 'hosted-no-compact',
            'backend': 'hosted',
            'compaction': False,
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 400)
        self.assertIn('hosted', res.get('error', '').lower())

        # 3. local backend accepts compaction=False
        status, local_inst = await self.call('/instances', {
            'id': 'local-no-compact',
            'backend': 'local',
            'compaction': False,
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        self.assertFalse(local_inst['compaction'])
        local_settings = worker.settings(local_inst, 'http://runtime', 'cred', self.config)
        self.assertEqual(local_settings['compaction'], {'auto': False})

        # 4. default compaction is True for hosted and local
        status, def_inst = await self.call('/instances', {
            'id': 'def-compact',
            'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        self.assertTrue(def_inst['compaction'])
        def_settings = worker.settings(def_inst, 'http://runtime', 'cred', self.config)
        self.assertEqual(def_settings['compaction'], {'auto': True})

    async def test_upstream_context_error_propagation_and_no_premature_event(self):
        # Setup upstream server returning OpenAI context_length_exceeded
        async def upstream_handler(request):
            body = await request.json()
            if body.get('stream'):
                return web.Response(
                    body=b'data: {"choices":[{"delta":{"content":"starting"}}]}\n\ndata: {"error":{"message":"Context length exceeded in stream","code":"context_length_exceeded"}}\n\n',
                    content_type='text/event-stream'
                )
            return web.json_response({
                'error': {
                    'message': "This model's maximum context length is 8192 tokens. However, your messages resulted in 9000 tokens.",
                    'type': 'invalid_request_error',
                    'code': 'context_length_exceeded'
                }
            }, status=400)

        mock_app = web.Application()
        mock_app.router.add_post('/v1/chat/completions', upstream_handler)
        mock_runner, mock_url = await start_server(mock_app)
        self.addAsyncCleanup(mock_runner.cleanup)

        self.app['service']['config']['backends']['hosted']['url'] = mock_url + '/v1'
        await self.call('/instances', {
            'id': 'agent-test',
            'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []}
        })
        auth_hdr = {'Authorization': 'Bearer ' + service.instance_token(self.app['service'], 'agent-test')}

        # 1. Non-streaming context error returns 400 with recognizable OpenAI code context_length_exceeded
        payload = {'messages': [{'role': 'user', 'content': 'prompt'}]}
        async with self.http.post(self.url + '/v1/chat/completions', json=payload, headers=auth_hdr) as response:
            self.assertEqual(response.status, 400)
            res_json = await response.json()
            self.assertEqual(res_json['error']['code'], 'context_length_exceeded')

        # 2. Transient error must NOT emit context.exhausted event
        status, events = await self.call('/instances/agent-test/events')
        self.assertEqual(status, 200)
        self.assertFalse(any(e['kind'] == 'context.exhausted' for e in events))

    async def test_terminal_exhaustion_persistence_and_event(self):
        # Create instance
        status, inst = await self.call('/instances', {
            'id': 'exhausted-agent',
            'backend': 'local',
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        ident = 'exhausted-agent'
        state_root = self.root / 'state'
        inst_dir = state_root / 'instances' / ident
        inst_dir.mkdir(parents=True, exist_ok=True)
        (inst_dir / 'password').write_text('test-pw')

        # Submit request
        status, req = await self.call(f'/instances/{ident}/inputs', {'id': 'req-exhaust', 'text': 'Exhaust me'})
        self.assertEqual(status, 200)

        # Mock OpenCode native server export with terminal context exhaustion
        fake_messages = [
            {'type': 'user', 'role': 'user', 'content': 'Exhaust me'},
            {
                'type': 'assistant',
                'role': 'assistant',
                'finish': 'error',
                'error': {
                    'code': 'context_length_exceeded',
                    'message': 'Maximum context length reached after compaction attempt'
                }
            }
        ]
        fake_export = {
            'data': {
                'info': {'id': inst['session'], 'title': ident},
                'messages': fake_messages
            }
        }

        def fake_native(url, password, action, body=None, **_):
            if 'export' in action:
                return fake_export
            if 'wait' in action:
                return {}
            return {}

        fake_proc = MagicMock()
        proc_polls = 0
        def fake_poll():
            nonlocal proc_polls
            proc_polls += 1
            return 0 if proc_polls > 8 else None
        fake_proc.poll = fake_poll
        fake_proc.pid = 99999

        with patch('cointos_scheduler.worker.launch', return_value=(fake_proc, 'http://127.0.0.1:9999', {})), \
             patch('cointos_scheduler.worker.native', side_effect=fake_native), \
             patch('cointos_scheduler.worker.observe', return_value=None):
            os.environ['COINTOS_SCHEDULER_URL'] = self.url
            os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = service.instance_token(self.app['service'], ident)
            worker.work(state_root, ident)

        # 1. Instance and request marked 'exhausted'
        status, updated_inst = await self.call(f'/instances/{ident}')
        self.assertEqual(status, 200)
        self.assertEqual(updated_inst['state'], 'exhausted')

        with contextlib.closing(store.connect(state_root)) as db:
            db_req = store.require(db, 'requests', 'req-exhaust')
            self.assertEqual(db_req['state'], 'exhausted')

            # 2. Durable context.exhausted event emitted once
            events = store.events(db, ident)
            exhausted_events = [e for e in events if e['kind'] == 'context.exhausted']
            self.assertEqual(len(exhausted_events), 1)
            ev_data = exhausted_events[0]['data']
            self.assertEqual(ev_data['session'], inst['session'])
            self.assertEqual(ev_data['request'], 'req-exhaust')
            self.assertTrue(ev_data['transcript_available'])

        # 3. GET /instances/ID/transcript returns retained projected native export
        status, transcript = await self.call(f'/instances/{ident}/transcript')
        self.assertEqual(status, 200)
        self.assertEqual(transcript['format'], 'opencode.projected.v1')
        self.assertEqual(transcript['data']['messages'], fake_messages)

        # 4. Client transcript helper works
        t_data = await asyncio.to_thread(client.transcript, self.url, self.app['service']['token'], ident)
        self.assertEqual(t_data['format'], 'opencode.projected.v1')

        # 5. Resuming exhausted instance is rejected
        status, res = await self.call(f'/instances/{ident}/resume', {})
        self.assertEqual(status, 400)
        self.assertIn('exhausted', res.get('error', '').lower())

        # 6. Subsequent requests or inputs rejected
        status, res = await self.call(f'/instances/{ident}/inputs', {'text': 'after exhaustion'})
        self.assertEqual(status, 400)
        self.assertIn('exhausted', res.get('error', '').lower())

        # 7. Files are preserved
        self.assertTrue((inst_dir / 'transcript.json').exists())
        self.assertTrue((inst_dir / 'password').exists())

    async def test_inputs_idempotency_and_queue_mode(self):
        status, inst = await self.call('/instances', {
            'id': 'idem-agent',
            'backend': 'local',
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        ident = 'idem-agent'

        # Idempotency test for /inputs
        status, in1 = await self.call(f'/instances/{ident}/inputs', {'id': 'in-1', 'text': 'first input'})
        self.assertEqual(status, 200)
        self.assertEqual(in1['mode'], 'inject')

        # Replay same
        status, in1_replay = await self.call(f'/instances/{ident}/inputs', {'id': 'in-1', 'text': 'first input'})
        self.assertEqual(status, 200)
        self.assertEqual(in1['fingerprint'], in1_replay['fingerprint'])

        # Replay conflicting
        status, err = await self.call(f'/instances/{ident}/inputs', {'id': 'in-1', 'text': 'conflicting text'})
        self.assertEqual(status, 400)

        # Queue mode test
        status, in_queue = await self.call(f'/instances/{ident}/inputs', {'id': 'in-q', 'text': 'queue input', 'mode': 'queue'})
        self.assertEqual(status, 200)
        self.assertEqual(in_queue['mode'], 'queue')

        # Client inputs helper
        res = await asyncio.to_thread(client.inputs, self.url, self.app['service']['token'], ident, 'client text', id='c-in')
        self.assertEqual(res['id'], 'c-in')
        self.assertEqual(res['mode'], 'inject')

    async def test_busy_idle_injection_race_and_re_wait(self):
        status, inst = await self.call('/instances', {
            'id': 'race-agent',
            'backend': 'local',
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        ident = 'race-agent'
        state_root = self.root / 'state'
        inst_dir = state_root / 'instances' / ident
        inst_dir.mkdir(parents=True, exist_ok=True)
        (inst_dir / 'password').write_text('test-pw')

        # Submit main request
        status, req = await self.call(f'/instances/{ident}/inputs', {'id': 'req-main', 'text': 'Main turn'})
        self.assertEqual(status, 200)

        prompt_calls = []
        wait_calls = []
        fake_messages = [
            {'type': 'user', 'role': 'user', 'content': 'Main turn'},
            {'type': 'assistant', 'role': 'assistant', 'finish': 'stop'}
        ]

        def fake_native(url, password, action, body=None, **_):
            if 'export' in action:
                return {'data': {'info': {'id': inst['session']}, 'messages': fake_messages}}
            if 'prompt' in action:
                prompt_calls.append(body)
                return {}
            if 'wait' in action:
                wait_calls.append(time.time())
                return {}
            return {}

        with store.transaction(state_root) as db:
            running=store.require(db,'requests','req-main');running['state']='running'
            store.put(db,'requests','req-main',running)
        active_injected = []
        # Enqueue busy injection input
        status, busy_in = await self.call(f'/instances/{ident}/inputs', {'id': 'busy-in', 'text': 'busy steer input'})
        self.assertEqual(status, 200)

        # 1. Direct check of admit_and_inject during busy execution
        with patch('cointos_scheduler.worker.native', side_effect=fake_native):
            admitted = worker.admit_and_inject(state_root, ident, 'http://native', 'pw', inst['session'], active_injected)

        self.assertEqual(admitted, 1)
        self.assertEqual(active_injected, ['busy-in'])
        self.assertEqual(len(prompt_calls), 1)
        self.assertEqual(prompt_calls[0]['delivery'], 'steer')
        self.assertTrue(prompt_calls[0]['resume'])
        self.assertEqual(prompt_calls[0]['text'], 'busy steer input')

        with contextlib.closing(store.connect(state_root)) as db:
            inj_record = store.require(db, 'requests', 'busy-in')
            self.assertEqual(inj_record['state'], 'running')

        # 2. Test full worker execution loop with injection and race re-wait
        # Create fresh instance for full work loop
        status, inst2 = await self.call('/instances', {
            'id': 'full-race-agent',
            'backend': 'local',
            'station': {'directory': str(self.work), 'tools': []}
        })
        ident2 = 'full-race-agent'
        inst2_dir = state_root / 'instances' / ident2
        inst2_dir.mkdir(parents=True, exist_ok=True)
        (inst2_dir / 'password').write_text('test-pw')

        status, req2 = await self.call(f'/instances/{ident2}/inputs', {'id': 'req-turn', 'text': 'Turn start'})
        self.assertEqual(status, 200)

        # Input arrives to be injected
        status, in_steer = await self.call(f'/instances/{ident2}/inputs', {'id': 'steer-1', 'text': 'steer message'})
        self.assertEqual(status, 200)

        fake_proc = MagicMock()
        proc_polls2 = 0
        def fake_poll2():
            nonlocal proc_polls2
            proc_polls2 += 1
            return 0 if proc_polls2 > 10 else None
        fake_proc.poll = fake_poll2
        fake_proc.pid = 99998

        prompts2 = []
        waits2 = []
        fake_export2 = {
            'data': {
                'info': {'id': inst2['session']},
                'messages': [
                    {'type': 'user', 'role': 'user', 'content': 'Turn start'},
                    {'type': 'user', 'role': 'user', 'content': 'steer message'},
                    {'type': 'assistant', 'role': 'assistant', 'finish': 'stop'}
                ]
            }
        }

        def fake_native2(url, password, action, body=None, **_):
            if 'export' in action:
                return fake_export2
            if 'prompt' in action:
                prompts2.append(body)
                return {}
            if 'wait' in action:
                waits2.append(time.time())
                return {}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(fake_proc, 'http://127.0.0.1:9998', {})), \
             patch('cointos_scheduler.worker.native', side_effect=fake_native2), \
             patch('cointos_scheduler.worker.observe', return_value=None):
            os.environ['COINTOS_SCHEDULER_URL'] = self.url
            os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = service.instance_token(self.app['service'], ident2)
            worker.work(state_root, ident2)

        with contextlib.closing(store.connect(state_root)) as db:
            r1 = store.require(db, 'requests', 'req-turn')
            r2 = store.require(db, 'requests', 'steer-1')
            self.assertEqual(r1['state'], 'complete')
            self.assertEqual(r2['state'], 'complete')

        # Steer was injected preserving writing/tools:
        steer_calls = [p for p in prompts2 if p.get('delivery') == 'steer']
        self.assertEqual(len(steer_calls), 1)
        self.assertTrue(steer_calls[0]['resume'])
        self.assertEqual(steer_calls[0]['text'], 'steer message')

    async def test_idle_input_context_projection_preserves_tools_and_boundary(self):
        # Native OpenCode makes an inference call to /v1/chat/completions
        # containing completed tool effects
        received_body = []
        async def upstream_handler(request):
            body = await request.json()
            received_body.append(body)
            return web.Response(
                body=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
                content_type='text/event-stream'
            )

        mock_app = web.Application()
        mock_app.router.add_post('/v1/chat/completions', upstream_handler)
        mock_runner, mock_url = await start_server(mock_app)
        self.addAsyncCleanup(mock_runner.cleanup)
        self.app['service']['config']['backends']['hosted']['url'] = mock_url + '/v1'

        # Create instance
        status, inst = await self.call('/instances', {
            'id': 'ctx-agent',
            'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': []}
        })
        self.assertEqual(status, 200)
        ident = 'ctx-agent'

        # Submit input with context
        status, in_record = await self.call(f'/instances/{ident}/inputs', {
            'id': 'in-tool-ctx',
            'text': 'perform task',
            'context': {
                'version': 1,
                'instructions': 'keep context',
                'history': [{'role': 'user', 'content': 'prior history'}],
                'wake': 'wake instruction'
            }
        })
        self.assertEqual(status, 200)

        # In store, simulate worker setting this input as active_request
        with store.transaction(self.root / 'state') as db:
            inst_rec = store.require(db, 'instances', ident)
            inst_rec['active_request'] = 'in-tool-ctx'
            store.put(db, 'instances', ident, inst_rec)

        tool_msg = {'role': 'tool', 'tool_call_id': 'call_1', 'content': 'tool effect completed'}
        payload = {
            'messages': [
                {'role': 'system', 'content': 'system instruction'},
                {'role': 'user', 'content': 'perform task'},
                {'role': 'assistant', 'tool_calls': [{'id': 'call_1'}]},
                tool_msg
            ],
            'stream': True
        }
        auth_hdr = {'Authorization': 'Bearer ' + service.instance_token(self.app['service'], ident)}
        async with self.http.post(self.url + '/v1/chat/completions', json=payload, headers=auth_hdr) as response:
            self.assertEqual(response.status, 200)

        # Verify context projection boundary and completed tools survive
        self.assertEqual(len(received_body), 1)
        projected = received_body[0]
        # Completed tools survive at the end
        self.assertEqual(projected['messages'][-1], tool_msg)
        # Context history and instructions projected
        contents = [m.get('content') for m in projected['messages']]
        self.assertIn('prior history', contents)
        self.assertIn('perform task', contents)
