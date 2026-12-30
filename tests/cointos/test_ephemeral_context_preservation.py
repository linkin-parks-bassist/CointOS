"""End-to-end event-service -> runtime-gateway -> scripted-provider tests for ephemeral native history preservation."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
from aiohttp import ClientSession, web
from cointos import service as events_service, storage as dbs
from cointos_scheduler import service as runtime_service, store as runtime_store
from tests import inprocess_http

pytestmark = pytest.mark.usefixtures('event_connections', 'persona_only')


async def start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, 'http://127.0.0.1:' + str(port)


class EphemeralContextPreservation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='generated-ephemeral-ctx-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.global_tree = self.root / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)
        self.provider_requests = []

        async def upstream(request):
            self.provider_requests.append(await request.json())
            return web.Response(
                body=b'data: {"choices":[{"delta":{"content":"ok"}}]}' + b'\n\ndata: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        self.provider_runner, provider_url = await start(provider)
        self.addAsyncCleanup(self.provider_runner.cleanup)

        runtime_cfg = {
            'poll_seconds': 999,
            'heartbeat_seconds': 999,
            'backends': {
                'fixture': {
                    'mode': 'request',
                    'location': 'hosted',
                    'model': 'fixture',
                    'url': provider_url + '/v1',
                    'message_prefix_field': 'cache_prefix_messages',
                }
            },
        }
        self.worker_patch = patch.object(runtime_service, 'ensure_worker')
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)

        self.runtime_app = runtime_service.application(self.root / 'runtime', runtime_cfg, 'http://placeholder')
        self.runtime_runner, scheduler_url = await start(self.runtime_app)
        self.addAsyncCleanup(self.runtime_runner.cleanup)
        self.runtime_app['service']['url'] = scheduler_url

        # Reuse one loopback connection for the many scheduler RPCs. Keep
        # authentication, JSON serialization and the real gateway handlers.
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

        async def runtime(state, action, body=None):
            headers = {'Authorization': 'Bearer ' + state['runtime_token']}
            async with self.http.request('GET' if body is None else 'POST',
                    scheduler_url + '/' + action.lstrip('/'), headers=headers, json=body) as response:
                if response.status >= 400:
                    raise inprocess_http._failure(response.status, await response.text())
                return await response.json()

        self.enterContext(patch.object(events_service, 'runtime', runtime))
        self.events_app = events_service.application(
            self.root / 'events',
            {
                'poll_seconds': 999,
                'scheduler_url': scheduler_url,
                'scheduler_token_file': str(self.root / 'runtime/token'),
                'global_tree': str(self.global_tree),
            },
            'http://placeholder',
        )
        self.events_runner, events_url = await start(self.events_app)
        self.addAsyncCleanup(self.events_runner.cleanup)
        self.events_app['service']['url'] = events_url
        self.state = self.events_app['service']

        events_service.save_object(self.state, 'stations', {'id': 'fixture', 'directory': str(self.work), 'tools': []})
        await events_service.identity_create(
            self.state,
            {
                'id': 'parent',
                'station': 'fixture',
                'backend': 'fixture',
                'context': 'Persistent parent persona.',
                'event_history': {'max_events': 4, 'trim_events': 2, 'include': [{'stream': 'agent.messages'}]},
            },
        )
        self.parent_exec = events_service.execution(self.state, 'identity:parent')
        self.parent_actor = {'identity': 'parent', 'execution': self.parent_exec, 'ephemeral': False}

    def _activate_latest_request(self, instance_id):
        with runtime_store.transaction(self.root / 'runtime') as db:
            reqs = [r for r in runtime_store.all_records(db, 'requests') if r['instance'] == instance_id]
            reqs.sort(key=lambda r: r['created_at'])
            latest = reqs[-1]
            inst = runtime_store.require(db, 'instances', instance_id)
            inst['active_request'] = latest['id']
            inst['state'] = 'running'
            runtime_store.put(db, 'instances', instance_id, inst)
            return latest

    async def _infer(self, instance_id, messages):
        headers = {'Authorization': 'Bearer ' + runtime_service.instance_token(self.runtime_app['service'], instance_id)}
        async with self.http.post(
            self.runtime_app['service']['url'] + '/v1/chat/completions',
            json={'messages': messages, 'stream': True},
            headers=headers,
        ) as resp:
            text = await resp.text()
            self.assertEqual(resp.status, 200, text)

    async def _deliver_pending(self):
        with contextlib.closing(dbs.connect(self.state['root'])) as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM deliveries WHERE status='pending' ORDER BY id")]
        for row in rows:
            await events_service.deliver(self.state, row)

    @pytest.mark.slow
    async def test_revival_rebuilds_local_fallbacks_without_rewriting_the_original_job(self):
        routes = self.runtime_app['service']['config']['backends']
        self.state['config']['default_local_backend'] = 'local'
        for primary in ('fixture', 'local'):
            for name in ('local', 'gufo_custom', 'local_identity'):
                routes[name] = {**routes['fixture'], 'location': 'local'}
            job = await events_service.spawn(self.state, 'parent', 'Inspect widget.', 'start-' + primary,
                                             backend=primary)
            original = job['id']
            with runtime_store.transaction(self.root / 'runtime') as db:
                inst = runtime_store.require(db, 'instances', original)
                old = inst['backend_fallbacks']
                self.assertIn('gufo_custom', old)
                inst.update(state='complete', result='done')
                runtime_store.put(db, 'instances', original, inst)
                runtime_store.put(db, 'transcripts', original, {'format': 'opencode.projected.v1',
                    'data': {'info': {'id': 's1'}, 'messages': ['m1']}})
            del routes['gufo_custom']
            request = {'id': original, 'operation': 'resume-' + primary}
            revived = await events_service.revive_ephemeral(self.state, 'parent', request)
            expected = [name for name in old if name != 'gufo_custom']
            self.assertEqual(expected.count('local'), int(primary != 'local'))
            self.assertIn('local_identity', expected)
            with contextlib.closing(runtime_store.reader(self.root / 'runtime')) as db:
                successor = runtime_store.require(db, 'instances', revived['id'])
                self.assertEqual(successor['backend'], primary)
                self.assertEqual(successor['backend_fallbacks'], expected)
                self.assertEqual(runtime_store.require(db, 'instances', original)['backend_fallbacks'], old)
            with contextlib.closing(dbs.reader(self.state['root'])) as db:
                self.assertEqual(dbs.require(db, 'ephemera', original)['options']['backend_fallbacks'], old)
                self.assertEqual(dbs.require(db, 'ephemera', revived['id'])['options']['backend_fallbacks'], expected)

    async def test_revived_ephemeral_followup_preserves_prior_detail_and_tool_trace_to_provider(self):
        job = await events_service.spawn(
            self.state, 'parent', 'Inspect generated widget and record serial.', 'op-revive-1', backend='fixture',
        )
        job_id = job['id']
        init_req = self._activate_latest_request(job_id)
        self.assertIs(init_req['context'].get('preserve_native_history'), True)

        prior_tool_call = {'role': 'assistant', 'tool_calls': [{'id': 'tc_read', 'type': 'function', 'function': {'name': 'read_widget', 'arguments': '{}'}}]}
        prior_tool_result = {'role': 'tool', 'tool_call_id': 'tc_read', 'content': 'serial=WIDGET-7741'}
        prior_assistant = {'role': 'assistant', 'content': 'Completed inspection: serial is WIDGET-7741.'}
        turn1_messages = [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': init_req['text']},
            prior_tool_call,
            prior_tool_result,
        ]
        await self._infer(job_id, turn1_messages)

        # Mark first job complete and exportable for revival.
        with runtime_store.transaction(self.root / 'runtime') as db:
            inst = runtime_store.require(db, 'instances', job_id)
            inst['state'] = 'complete'
            inst['result'] = 'done'
            runtime_store.put(db, 'instances', job_id, inst)
        fake_transcript = {'format': 'opencode.projected.v1', 'data': {'info': {'id': 's1'}, 'messages': ['m1']}}
        with runtime_store.transaction(self.root / 'runtime') as db:
            runtime_store.put(db, 'transcripts', job_id, fake_transcript)
        revived = await events_service.revive_ephemeral(self.state, 'parent', {'id': job_id, 'operation': 'revive-1'})
        revived_id = revived['id']
        self.assertNotEqual(revived_id, job_id)

        # Send follow-up message from parent -> delivers to revived ephemeral via events_service.deliver().
        await events_service.tool(
            self.state, self.parent_actor, 'send_message',
            {'to': job_id, 'text': 'Confirm the exact widget serial you recorded.', 'id': 'msg-revive-followup'},
        )
        await self._deliver_pending()
        followup_req = self._activate_latest_request(revived_id)
        self.assertIs(followup_req['context'].get('preserve_native_history'), True)

        # Next model call on revived instance carries imported prior native transcript + follow-up user message.
        revived_messages = turn1_messages + [prior_assistant, {'role': 'user', 'content': followup_req['text']}]
        await self._infer(revived_id, revived_messages)
        sent = self.provider_requests[-1]
        self.assertIn('Inspect generated widget and record serial.', json.dumps(sent['messages']))
        self.assertIn('WIDGET-7741', json.dumps(sent['messages']))
        self.assertIn(prior_tool_call, sent['messages'])
        self.assertIn(prior_tool_result, sent['messages'])
        self.assertIn(prior_assistant, sent['messages'])
        self.assertEqual(
            sum(1 for m in sent['messages'] if m.get('role') == 'user' and m.get('content') == followup_req['text']),
            1,
        )
        self.assertEqual(sent['messages'][sent['cache_prefix_messages']], {'role': 'user', 'content': followup_req['text']})

    async def test_dormant_live_ephemeral_wait_wake_and_persistent_identity_contrast(self):
        # 1. Still-alive child waits and wakes on follow-up delivery.
        child = await events_service.spawn(
            self.state, 'parent', 'Start long check then wait.', 'op-live-1', backend='fixture',
        )
        child_id = child['id']
        init_req = self._activate_latest_request(child_id)
        self.assertIs(init_req['context'].get('preserve_native_history'), True)

        wait_call = {'role': 'assistant', 'tool_calls': [{'id': 'tc_wait', 'type': 'function', 'function': {'name': 'wait_for_events', 'arguments': '{}'}}]}
        wait_out = {'role': 'tool', 'tool_call_id': 'tc_wait', 'content': 'waiting; checkpoint=LIVE-CHK-309'}
        wait_note = {'role': 'assistant', 'content': 'Dormant at checkpoint LIVE-CHK-309.'}
        turn1 = [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': init_req['text']},
            wait_call,
            wait_out,
        ]
        await self._infer(child_id, turn1)

        # Put same live child into dormant waiting state.
        with runtime_store.transaction(self.root / 'runtime') as db:
            inst = runtime_store.require(db, 'instances', child_id)
            inst['state'] = 'idle'
            inst['awaiting_event'] = True
            inst.pop('active_request', None)
            runtime_store.put(db, 'instances', child_id, inst)

        await events_service.tool(
            self.state, self.parent_actor, 'send_message',
            {'to': child_id, 'text': 'Wake up and continue from checkpoint.', 'id': 'msg-live-wake'},
        )
        await self._deliver_pending()
        wake_req = self._activate_latest_request(child_id)
        self.assertIs(wake_req['context'].get('preserve_native_history'), True)

        await self._infer(child_id, turn1 + [wait_note, {'role': 'user', 'content': wake_req['text']}])
        sent_live = self.provider_requests[-1]
        self.assertIn('Start long check then wait.', json.dumps(sent_live['messages']))
        self.assertIn('LIVE-CHK-309', json.dumps(sent_live['messages']))
        self.assertIn(wait_call, sent_live['messages'])
        self.assertIn(wait_out, sent_live['messages'])
        self.assertIn(wait_note, sent_live['messages'])
        self.assertEqual(
            sum(1 for m in sent_live['messages'] if m.get('role') == 'user' and m.get('content') == wake_req['text']),
            1,
        )
        self.assertEqual(sent_live['messages'][sent_live['cache_prefix_messages']], {'role': 'user', 'content': wake_req['text']})

        # 2. Persistent identity delivery must NOT set preserve_native_history and must still discard prior native turns.
        child_actor = {'identity': 'parent', 'execution': child_id, 'ephemeral': True}
        await events_service.tool(
            self.state, child_actor, 'send_message',
            {'to': 'parent', 'text': 'Child reporting to persistent parent.', 'id': 'msg-to-parent'},
        )
        await self._deliver_pending()
        parent_req = self._activate_latest_request(self.parent_exec)
        self.assertFalse(parent_req['context'].get('preserve_native_history'))

        await self._infer(self.parent_exec, [
            {'role': 'system', 'content': 'native harness'},
            {'role': 'user', 'content': 'old native persistent turn'},
            {'role': 'assistant', 'content': 'DISCARDED-PERSISTENT-NATIVE'},
            {'role': 'user', 'content': parent_req['text']},
        ])
        sent_parent = self.provider_requests[-1]
        self.assertNotIn('DISCARDED-PERSISTENT-NATIVE', json.dumps(sent_parent['messages']))
        self.assertEqual(sent_parent['messages'][-1], {'role': 'user', 'content': parent_req['text']})
