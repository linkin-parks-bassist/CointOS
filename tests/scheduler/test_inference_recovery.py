"""Scripted-provider tests for canonical-safe automatic inference recovery."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import pytest

from aiohttp import ClientSession, web
from cointos_scheduler import service, store
from tests.scheduler.test_runtime import start


def _sse_chunk(content=None, finish=None, chunk_id='chatcmpl-scripted'):
    delta = {}
    if content is not None:
        delta['content'] = content
    payload = {
        'id': chunk_id,
        'object': 'chat.completion.chunk',
        'model': 'fixture',
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }
    return ('data: ' + json.dumps(payload) + '\n\n').encode()


class InferenceHTTPFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='inference-recovery-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.worker_patch = patch.object(service, 'ensure_worker')
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

    async def start_runtime(self, upstream_url, *, location='hosted', extra_config=None):
        config = {
            'poll_seconds': 0.02,
            'retry_base_seconds': 0.01,
            'retry_max_seconds': 0.02,
            'inference_retry_attempts': 3,
            'backends': {
                'fixture': {
                    'mode': 'request',
                    'location': location,
                    'model': 'fixture',
                    'url': upstream_url + '/v1',
                }
            },
            **(extra_config or {}),
        }
        app = service.application(self.root / 'state', config, 'http://generated')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        return app, runner, url

    def _auth(self, app, ident='agent1'):
        return {'Authorization': 'Bearer ' + service.instance_token(app['service'], ident)}

    def _create_instance(self, app, ident='agent1', **extra):
        return service.create(app['service'], {
            'id': ident,
            'backend': 'fixture',
            'station': {'directory': str(self.work), 'tools': ['read']},
            **extra,
        })

class InferenceRecoveryTest(InferenceHTTPFixture):
    async def test_first_event_request_has_a_proper_prefix_without_recovery(self):
        received=[]
        async def upstream(request):
            body=await request.json();received.append(body)
            prefix=body.get('cache_prefix_messages')
            if prefix is not None and not 0 < prefix < len(body['messages']):
                return web.json_response({'error':'cache_prefix_messages requires a proper Coin message prefix'},status=400)
            return web.Response(body=_sse_chunk('first-attempt reply')+_sse_chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
        provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream)
        runner,provider_url=await start(provider);self.addAsyncCleanup(runner.cleanup)
        app,_,url=await self.start_runtime(provider_url)
        app['service']['config']['backends']['fixture']['message_prefix_field']='cache_prefix_messages'
        self._create_instance(app)
        request=service.submit_input(app['service'],'agent1',{'id':'event','text':'current event',
            'context':{'version':1,'instructions':'identity instructions','history':[{'role':'user','content':'prior event'}],'wake':''}})
        with store.transaction(app['service']['root']) as db:
            instance=store.require(db,'instances','agent1');instance['active_request']=request['id'];store.put(db,'instances','agent1',instance)
        body={'stream':True,'messages':[{'role':'system','content':'native harness'},{'role':'user','content':'current event'}]}
        async with self.http.post(url+'/v1/chat/completions',json=body,headers=self._auth(app)) as response:
            self.assertEqual(response.status,200);self.assertIn('first-attempt reply',await response.text())
        self.assertEqual(len(received),1)
        self.assertEqual(received[0]['messages'][received[0]['cache_prefix_messages']]['content'],'current event')

    async def test_unsupported_image_becomes_error_text_and_continues(self):
        received = []
        async def upstream(request):
            body = await request.json()
            received.append(body)
            if len(received) == 1:
                return web.json_response({'error': {'message':
                    'model does not support image input'}}, status=400)
            return web.Response(body=_sse_chunk('continued') + _sse_chunk(finish='stop') +
                b'data: [DONE]\n\n', content_type='text/event-stream')
        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        runner, provider_url = await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app, _, url = await self.start_runtime(provider_url)
        self._create_instance(app)
        messages = [
            {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'read1',
                'type': 'function', 'function': {'name': 'read', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'read1', 'content': [
                {'type': 'text', 'text': 'tool receipt'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,fixture'}}]},
            {'role': 'user', 'content': 'Please continue'}]
        async with self.http.post(url + '/v1/chat/completions',
                json={'stream': True, 'messages': messages}, headers=self._auth(app)) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('continued', await response.text())
        self.assertEqual(len(received), 2)
        self.assertEqual(received[1]['messages'][0], messages[0])
        tool = received[1]['messages'][1]
        self.assertEqual(tool['tool_call_id'], 'read1')
        self.assertEqual(tool['content'][0]['text'], 'tool receipt')
        self.assertIn('Image input error', tool['content'][1]['text'])
        self.assertEqual(tool['content'][1]['type'], 'text')
        self.assertEqual(received[1]['messages'][2], messages[2])
        self.assertEqual(received[0]['messages'][1], messages[1])

    async def test_image_fallback_is_bounded_when_sanitized_request_fails(self):
        calls = []
        async def upstream(request):
            calls.append(await request.json())
            return web.json_response({'error': 'model does not support image input'}, status=400)
        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        runner, provider_url = await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app, _, url = await self.start_runtime(provider_url)
        self._create_instance(app)
        async with self.http.post(url + '/v1/chat/completions', json={'stream': False,
                'messages': [{'role': 'user', 'content': [{'type': 'image_url',
                'image_url': {'url': 'data:image/png;base64,fixture'}}]}]},
                headers=self._auth(app)) as response:
            self.assertEqual(response.status, 502)
            self.assertFalse((await response.json())['error']['retryable'])
        self.assertEqual(len(calls), 2)

    async def test_upstream_rejection_preserves_its_reason_for_diagnosis(self):
        async def upstream(request):
            return web.json_response({'error': 'generated invalid cache prefix'}, status=400)
        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        runner, provider_url = await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app, _, url = await self.start_runtime(provider_url, extra_config={'inference_retry_attempts': 1})
        self._create_instance(app)
        async with self.http.post(url + '/v1/chat/completions',
                json={'stream': True, 'messages': [{'role': 'user', 'content': 'generated input'}]},
                headers=self._auth(app)) as response:
            self.assertEqual(response.status, 502)
            result = await response.json()
            self.assertFalse(result['error']['retryable'])
            self.assertIn('generated invalid cache prefix', result['error']['message'])

    async def test_transient_503_recovers_in_call_preserving_completed_tools(self):
        attempts = []

        async def upstream(request):
            body = await request.json()
            attempts.append(body)
            if len(attempts) < 3:
                return web.Response(status=503, text='temporary provider overload')
            stream = _sse_chunk('Recovered after 503') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n'
            return web.Response(body=stream, content_type='text/event-stream')

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu)
        self._create_instance(app)

        payload = {
            'stream': True,
            'messages': [
                {'role': 'user', 'content': 'Read the file and summarize it.'},
                {'role': 'assistant', 'content': None, 'tool_calls': [
                    {'id': 'call_1', 'type': 'function', 'function': {'name': 'read', 'arguments': '{"path":"a.txt"}'}}
                ]},
                {'role': 'tool', 'tool_call_id': 'call_1', 'content': 'completed-tool-output-preserved'},
            ],
        }
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            text = await resp.text()
            self.assertIn('Recovered after 503', text)
            self.assertIn('[DONE]', text)

        self.assertEqual(len(attempts), 3)
        for sent in attempts:
            tool_msgs = [m for m in sent['messages'] if m.get('role') == 'tool']
            self.assertEqual(len(tool_msgs), 1)
            self.assertEqual(tool_msgs[0]['content'], 'completed-tool-output-preserved')

        with contextlib.closing(store.connect(app['service']['root'])) as db:
            err_events = store.events(db, 'agent1', kind='inference.error')
        self.assertEqual(len(err_events), 2)

        # Replay after completion serves cached chunks without calling upstream again.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('Recovered after 503', await resp.text())
        self.assertEqual(len(attempts), 3)

    async def test_truncated_stream_before_done_recovers_with_clean_replay(self):
        calls = 0

        async def upstream(request):
            nonlocal calls
            await request.json()
            calls += 1
            if calls == 1:
                return web.Response(body=_sse_chunk('partial-broken-chunk'), content_type='text/event-stream')
            return web.Response(
                body=_sse_chunk('clean-final-answer') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu)
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'hello'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            first_text = await resp.text()
            self.assertIn('partial-broken-chunk', first_text)
            self.assertIn('interrupted', first_text)

        # Retry exact same payload WITHOUT explicit /resume -> succeeds cleanly!
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            second_text = await resp.text()
            self.assertIn('clean-final-answer', second_text)
            self.assertIn('[DONE]', second_text)
            self.assertNotIn('partial-broken-chunk', second_text)

        # Subsequent replay must ONLY contain the winning attempt's chunks.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            replay_text = await resp.text()
            self.assertIn('clean-final-answer', replay_text)
            self.assertNotIn('partial-broken-chunk', replay_text)
        self.assertEqual(calls, 2)

    async def test_controller_restart_during_inflight_recovers_without_resume(self):
        calls = 0

        async def upstream(request):
            nonlocal calls
            await request.json()
            calls += 1
            return web.Response(
                body=_sse_chunk('post-restart-ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app1, runner1, _ = await self.start_runtime(pu)
        inst = self._create_instance(app1)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'before restart'}]}
        canonical_body = {**payload, 'user': inst['id'], 'runtime_instance': inst['id']}
        ident = store.digest([inst['id'], None, inst['generation'], canonical_body])
        with store.transaction(app1['service']['root']) as db:
            store.put(db, 'inference', ident, {'id': ident, 'state': 'running', 'native': None})

        # Simulate controller restart: shutdown + fresh startup marks running -> uncertain.
        await runner1.cleanup()
        app2, _, url2 = await self.start_runtime(pu)
        with contextlib.closing(store.connect(app2['service']['root'])) as db:
            self.assertEqual(store.require(db, 'inference', ident)['state'], 'uncertain')

        # Retrying the exact same payload recovers automatically with zero manual resume.
        async with self.http.post(url2 + '/v1/chat/completions', json=payload, headers=self._auth(app2)) as resp:
            self.assertEqual(resp.status, 200)
            text = await resp.text()
            self.assertIn('post-restart-ok', text)
            self.assertIn('[DONE]', text)
        self.assertEqual(calls, 1)

    @pytest.mark.slow  # six sequential provider round trips exceed the 0.1s quick limit
    async def test_extended_outage_paces_retries_without_retry_count_deadend(self):
        calls = 0

        async def upstream(request):
            nonlocal calls
            await request.json()
            calls += 1
            if calls <= 5:
                return web.Response(status=503, text='provider still down')
            return web.Response(
                body=_sse_chunk('back-online') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, extra_config={'inference_retry_attempts': 2})
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'wait for provider'}]}
        # First call exhausts in-call attempts (1, 2) -> 502 retryable (NOT 400).
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 502)
            self.assertIn('Retry-After', resp.headers)
        # Second call exhausts in-call attempts (3, 4) -> 502 retryable (still NOT 400).
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 502)
        # Third call tries attempt 5 (503) then attempt 6 -> succeeds!
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('back-online', await resp.text())
        self.assertEqual(calls, 6)

    async def test_stream_log_off_preserves_delivery_and_lifecycle(self):
        calls = []
        async def upstream(request):
            calls.append(await request.json())
            return web.Response(body=_sse_chunk('delivered') + _sse_chunk(finish='stop') +
                                b'data: [DONE]\n\n', content_type='text/event-stream')

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        runner, provider_url = await start(provider)
        self.addAsyncCleanup(runner.cleanup)
        app, _, url = await self.start_runtime(provider_url, extra_config={'stream_log': False})
        self._create_instance(app)
        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'fixture'}]}
        with patch.object(service, '_ChunkReceipts', side_effect=AssertionError('unexpected log')):
            for _ in range(2):
                async with self.http.post(url + '/v1/chat/completions', json=payload,
                                          headers=self._auth(app)) as response:
                    self.assertEqual(response.status, 200)
                    self.assertIn('delivered', await response.text())
        self.assertEqual(len(calls), 2)
        with store.transaction(app['service']['root']) as db:
            for kind in ('output', 'chunk', 'native.turn.complete'):
                store.emit(db, 'agent1', kind, {})
            kinds = {e['kind'] for e in store.events(db)}
            self.assertIn('native.turn.complete', kinds)
            self.assertFalse(kinds & {'output', 'chunk'})
            store.configure_stream_log(db, True)
            store.emit(db, 'agent1', 'output', {})
            self.assertTrue(store.events(db, 'agent1', kind='output'))

    async def test_private_instance_recovery_and_replay_preserves_privacy(self):
        calls = 0

        async def upstream(request):
            nonlocal calls
            await request.json()
            calls += 1
            if calls == 1:
                return web.Response(status=503, text='transient')
            return web.Response(
                body=_sse_chunk('private-secret-reply') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, location='local')
        self._create_instance(app, privacy={'diagnostics': False})

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'private input'}]}
        # First call recovers from 503 automatically.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('private-secret-reply', await resp.text())
        # Re-sending exact same payload on a private instance must NOT 400 dead-end.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('private-secret-reply', await resp.text())
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            self.assertFalse(any(e['kind'] == 'chunk' for e in store.events(db)))

    async def test_concurrent_duplicate_inference_coalesces_instead_of_400(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def upstream(request):
            nonlocal calls
            await request.json()
            calls += 1
            started.set()
            await release.wait()
            return web.Response(
                body=_sse_chunk('coalesced-ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu)
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'duplicate race'}]}
        async def post():
            async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
                return resp.status, await resp.text()

        t1 = asyncio.create_task(post())
        await asyncio.wait_for(started.wait(), 5)
        t2 = asyncio.create_task(post())
        async with asyncio.timeout(2):
            while not next(iter(app['service']['inflight'].values()))._waiters:
                await asyncio.sleep(0)
        release.set()
        (s1, b1), (s2, b2) = await asyncio.gather(t1, t2)
        self.assertEqual((s1, s2), (200, 200))
        self.assertIn('coalesced-ok', b1)
        self.assertIn('coalesced-ok', b2)
        self.assertEqual(calls, 1)

    async def test_logprobs_body_default_stripped_and_cached_on_tools_stream_400(self):
        from cointos_scheduler import model as sched_model
        sched_model._NO_STREAM_TOOL_LOGPROBS.clear()
        seen_payloads = []

        async def upstream(request):
            body = await request.json()
            seen_payloads.append(body)
            if body.get('logprobs') and body.get('tools') and body.get('stream'):
                return web.json_response(
                    {'error': {'message': 'logprobs is not supported with tools + stream'}},
                    status=400,
                )
            return web.Response(
                body=_sse_chunk('qwen4-ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, location='local')
        backend_name = next(iter(app['service']['config']['backends']))
        app['service']['config']['backends'][backend_name]['body_defaults'] = {'logprobs': True, 'top_logprobs': 0}
        self._create_instance(app)

        tool_payload = {
            'stream': True,
            'tools': [{'type': 'function', 'function': {'name': 'ping', 'parameters': {'type': 'object'}}}],
            'messages': [{'role': 'user', 'content': 'first tool call'}],
        }
        async with self.http.post(url + '/v1/chat/completions', json=tool_payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('qwen4-ok', await resp.text())
        # First call tried with logprobs (400), then retried without logprobs (200).
        self.assertEqual(len(seen_payloads), 2)
        self.assertTrue(seen_payloads[0].get('logprobs'))
        self.assertNotIn('logprobs', seen_payloads[1])
        self.assertNotIn('top_logprobs', seen_payloads[1])

        # Second tools+stream call omits logprobs on the very first attempt (cached capability).
        tool_payload2 = {**tool_payload, 'messages': [{'role': 'user', 'content': 'second tool call'}]}
        async with self.http.post(url + '/v1/chat/completions', json=tool_payload2, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('qwen4-ok', await resp.text())
        self.assertEqual(len(seen_payloads), 3)
        self.assertNotIn('logprobs', seen_payloads[2])

        # Non-tools streaming call still includes body_defaults logprobs.
        plain_payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'plain chat'}]}
        async with self.http.post(url + '/v1/chat/completions', json=plain_payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(seen_payloads), 4)
        self.assertTrue(seen_payloads[3].get('logprobs'))

    async def test_optional_sampling_setting_400_falls_back_to_neutral_and_caches(self):
        from cointos_scheduler import model as sched_model
        sched_model._UNSUPPORTED_FORWARD_SETTINGS.clear()
        seen_payloads = []

        async def upstream(request):
            body = await request.json()
            seen_payloads.append(body)
            if body.get('presence_penalty', 0.0) != 0.0:
                return web.json_response(
                    {'error': {'message': 'presence_penalty is not supported on this backend'}},
                    status=400,
                )
            return web.Response(
                body=_sse_chunk('fallback-ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, location='local')
        self._create_instance(app)

        payload = {'stream': True, 'presence_penalty': 0.5, 'messages': [{'role': 'user', 'content': 'first'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('fallback-ok', await resp.text())
        self.assertEqual(len(seen_payloads), 2)
        self.assertEqual(seen_payloads[0]['presence_penalty'], 0.5)
        self.assertEqual(seen_payloads[1]['presence_penalty'], 0.0)

        # Second request uses cached fallback on the first attempt.
        payload2 = {'stream': True, 'presence_penalty': 0.5, 'messages': [{'role': 'user', 'content': 'second'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload2, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(seen_payloads), 3)
        self.assertEqual(seen_payloads[2]['presence_penalty'], 0.0)

    async def test_model_validate_and_service_enum_case_normalization(self):
        from cointos_scheduler import model as sched_model
        from cointos import dashboard as cointos_dashboard
        step_backend = {'mode': 'STEP', 'location': 'LOCAL', 'adapter': 'cointos_scheduler.control_socket', 'model': 'Qwen4'}
        sched_model.validate(step_backend)
        self.assertEqual((step_backend['mode'], step_backend['location']), ('step', 'local'))
        chunked_backend = {'mode': 'CHUNKED', 'location': 'local', 'adapter': 'cointos_scheduler.control_socket', 'model': 'Qwen4'}
        sched_model.validate(chunked_backend)
        self.assertEqual(chunked_backend['mode'], 'step')
        req_backend = {'mode': 'Request', 'location': 'Hosted', 'url': 'https://example.invalid/v1', 'model': 'm1'}
        sched_model.validate(req_backend)
        self.assertEqual((req_backend['mode'], req_backend['location']), ('request', 'hosted'))
        whole_backend = {'mode': 'Whole-Turn', 'location': 'local', 'url': 'http://127.0.0.1:8731/v1', 'model': 'Qwen4'}
        sched_model.validate(whole_backend)
        self.assertEqual(whole_backend['mode'], 'request')
        self.assertEqual(sched_model.mode_label('request'), 'whole-turn')
        self.assertEqual(sched_model.mode_label('step'), 'chunked')
        self.assertEqual(sched_model.mode_label('WHOLE_TURN'), 'whole-turn')
        self.assertEqual(sched_model.mode_label('opencode'), 'opencode')
        self.assertIn('Online · whole-turn', cointos_dashboard._HTML)
        self.assertNotIn('Online · request mode', cointos_dashboard._HTML)
        with self.assertRaises(ValueError):
            sched_model.validate({'mode': 'bogus', 'location': 'local', 'model': 'm1'})

    async def test_pause_stop_resume_atomically_align_inference_state_and_telemetry(self):
        from cointos_scheduler import inference_control
        provider = web.Application()
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, _ = await self.start_runtime(pu, location='local')
        svc = app['service']
        self._create_instance(app)

        # Seed an open running inference record + live decoding pool job + request_metrics entry.
        with store.transaction(svc['root']) as db:
            store.put(db, 'inference', 'inf_1', {'id': 'inf_1', 'instance': 'agent1', 'state': 'running'})
        svc['pools'].setdefault('local', {})['inf_1'] = {
            'id': 'inf_1', 'owner': 'agent1', 'paused': False,
            'native': {'prompt': [1, 2, 3], 'generated': [10, 11], 'decode_seconds': 0.5},
        }
        # Generated tokens survive between slices, so they cannot establish live decode.
        queued = inference_control.snapshot(svc)['instances']['agent1']
        self.assertEqual((queued['queued'], queued['decoding']), (1, 0))
        svc['throughput'].set_phase('agent1', 'decode')
        svc.setdefault('request_metrics', {})['inf_req'] = {
            'instance': 'agent1',
            'live': {'phase': 'decode', 'prompt_tokens': 100, 'generated_tokens': 20, 'prefill_tokens': 100, 'cache_tokens': 0},
        }

        # Both the pool job and the separate request observation are live.
        before = inference_control.snapshot(svc)
        self.assertEqual(before['generation']['running'], 2)
        self.assertEqual(before['instances']['agent1']['decoding'], 2)

        # 1. Pause atomically transitions inference record to 'paused' and removes it from live running/decoding telemetry.
        await service.control(svc, 'agent1', 'pause', 'cmd-pause-1')
        with contextlib.closing(store.connect(svc['root'])) as db:
            self.assertEqual(store.require(db, 'instances', 'agent1')['state'], 'paused')
            self.assertEqual(store.require(db, 'inference', 'inf_1')['state'], 'paused')
        during_pause = inference_control.snapshot(svc)
        self.assertEqual(during_pause['generation']['running'], 0)
        self.assertEqual(during_pause['requests'], [])
        self.assertNotIn('agent1', during_pause['instances'])

        # 2. Resume atomically restores inference record to 'running' and re-exposes the live job.
        await service.control(svc, 'agent1', 'resume', 'cmd-resume-1')
        with contextlib.closing(store.connect(svc['root'])) as db:
            self.assertEqual(store.require(db, 'inference', 'inf_1')['state'], 'running')
        after_resume = inference_control.snapshot(svc)
        self.assertEqual(after_resume['generation']['running'], 2)

        # 3. Stop atomically cancels open inference records and clears telemetry.
        await service.control(svc, 'agent1', 'stop', 'cmd-stop-1')
        with contextlib.closing(store.connect(svc['root'])) as db:
            self.assertEqual(store.require(db, 'inference', 'inf_1')['state'], 'cancelled')
        after_stop = inference_control.snapshot(svc)
        self.assertEqual(after_stop['generation']['running'], 0)

        # 4. Startup reconciliation repairs pre-existing stale running inference records.
        with store.transaction(svc['root']) as db:
            inst = store.require(db, 'instances', 'agent1')
            inst['state'] = 'paused'
            store.put(db, 'instances', 'agent1', inst)
            store.put(db, 'inference', 'inf_stale', {'id': 'inf_stale', 'instance': 'agent1', 'state': 'running'})
        service._reconcile_stale_inference_states(svc['root'])
        with contextlib.closing(store.connect(svc['root'])) as db:
            self.assertEqual(store.require(db, 'inference', 'inf_stale')['state'], 'paused')

    async def test_repeated_non_transient_refusal_escalates_to_400_and_emits_lifecycle_error(self):
        async def upstream(request):
            await request.json()
            return web.json_response({'error': 'unsupported request feature'}, status=400)

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, extra_config={'inference_retry_attempts': 1})
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'bad feature'}]}
        statuses = []
        for _ in range(3):
            async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
                statuses.append(resp.status)
                body = await resp.json()
                self.assertFalse(body['error']['retryable'])
        # First two preserve 502 retryable=false; 3rd escalates to HTTP 400 to stop infinite client retries.
        self.assertEqual(statuses, [502, 502, 400])
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            err_events = store.events(db, 'agent1', kind='inference.error')
        self.assertEqual(len(err_events), 3)
        self.assertEqual(err_events[-1]['data']['backend'], next(iter(app['service']['config']['backends'])))
        self.assertFalse(err_events[-1]['data']['transient'])
        self.assertEqual(err_events[-1]['data']['failures'], 3)

    async def test_explicit_user_pause_and_stop_still_block_inference(self):
        async def upstream(request):
            await request.json()
            return web.Response(status=503, text='down')

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu)
        self._create_instance(app)

        await service.control(app['service'], 'agent1', 'pause')
        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'while paused'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 403)

    async def test_native_retry_after_controller_restart_preserves_explicit_pause(self):
        calls = []

        async def upstream(request):
            calls.append(await request.json())
            return web.Response(
                body=_sse_chunk('explicitly-resumed') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream')

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, runner, _ = await self.start_runtime(pu)
        self._create_instance(app)
        service.submit_input(app['service'], 'agent1', {'id': 'retained', 'text': 'retained work'})
        with store.transaction(app['service']['root']) as db:
            retained = store.require(db, 'requests', 'retained')
            retained.update(state='interrupted', recovery=True, retry_at=0)
            store.put(db, 'requests', 'retained', retained)
        await service.control(app['service'], 'agent1', 'pause')
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            before = store.require(db, 'instances', 'agent1')
        await runner.cleanup()
        app, _, url = await self.start_runtime(pu)
        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'native pending retry'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 403)
            self.assertEqual(await resp.text(), 'instance is unavailable')
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            after = store.require(db, 'instances', 'agent1')
            self.assertEqual(store.require(db, 'requests', 'retained'), retained)
            self.assertEqual(store.all_records(db, 'inference'), [])
        self.assertEqual(after['state'], 'paused')
        self.assertEqual(after['generation'], before['generation'])
        self.assertEqual(calls, [])

        # Only an explicit resume permits the same native request to reach upstream.
        await service.control(app['service'], 'agent1', 'resume')
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('explicitly-resumed', await resp.text())
        self.assertEqual(len(calls), 1)

    async def test_reconcile_death_requeues_running_work_and_avoids_permanent_failed_trap(self):
        app, _, _ = await self.start_runtime('http://127.0.0.1:1')
        self._create_instance(app)
        req = service.submit_input(app['service'], 'agent1', {'id': 'req1', 'text': 'durable work'})
        with store.transaction(app['service']['root']) as db:
            inst = store.require(db, 'instances', 'agent1')
            inst.update(pid=999999, process_started='12345', active_request=req['id'])
            store.put(db, 'instances', 'agent1', inst)
            r = store.require(db, 'requests', req['id'])
            r['state'] = 'running'
            store.put(db, 'requests', req['id'], r)

        await service.reconcile_death(app['service'], 'agent1', 999999)
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            r_after = store.require(db, 'requests', req['id'])
            inst_after = store.require(db, 'instances', 'agent1')
            events = store.events(db, 'agent1')
        self.assertEqual(r_after['state'], 'interrupted')
        self.assertTrue(r_after['recovery'])
        self.assertNotEqual(inst_after['state'], 'failed')
        self.assertTrue(any(e['kind'] == 'request.interrupted' for e in events))
        self.assertTrue(any(e['kind'] == 'daemon.died' for e in events))

    async def test_worker_protocol_gate_removed_for_retained_worker(self):
        app, _, _ = await self.start_runtime('http://127.0.0.1:1')
        self._create_instance(app)
        with store.transaction(app['service']['root']) as db:
            inst = store.require(db, 'instances', 'agent1')
            inst.update(pid=os.getpid(), process_started='12345', worker_protocol=1)
            store.put(db, 'instances', 'agent1', inst)
        with patch.object(service, 'process_alive', return_value=True):
            accepted = service.submit_input(app['service'], 'agent1', {'id': 'r-legacy', 'text': 'still accepted'})
        self.assertEqual(accepted['state'], 'queued')

    async def test_controller_leaves_native_request_recovery_to_worker(self):
        app, _, _ = await self.start_runtime('http://127.0.0.1:1')
        self._create_instance(app, ident='active1')
        self._create_instance(app, ident='paused1')
        await service.control(app['service'], 'paused1', 'pause')
        with store.transaction(app['service']['root']) as db:
            store.put(db, 'requests', 'r-active', {'id': 'r-active', 'instance': 'active1', 'text': 'work', 'state': 'interrupted'})
            store.put(db, 'requests', 'r-paused', {'id': 'r-paused', 'instance': 'paused1', 'text': 'work', 'state': 'interrupted'})
        svc = app['service']
        maintained = asyncio.Event()
        original = service.reconcile_backend
        seen = set()
        async def observe(state, instance):
            await original(state, instance)
            seen.add(instance['id'])
            if seen == {'active1', 'paused1'}:
                maintained.set()
        with patch.object(service, 'reconcile_backend', observe):
            svc['maintain_wake'].set()
            await asyncio.wait_for(maintained.wait(), 2)
        with contextlib.closing(store.connect(app['service']['root'])) as db:
            r_active = store.require(db, 'requests', 'r-active')
            r_paused = store.require(db, 'requests', 'r-paused')
        self.assertEqual(r_active['state'], 'interrupted')
        self.assertEqual(r_paused['state'], 'interrupted')

    async def test_dispatch_pool_fails_cleanly_when_instance_stopped_while_queued(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def upstream(request):
            await request.json()
            started.set()
            await release.wait()
            return web.Response(
                body=_sse_chunk('ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        provider = web.Application()
        provider.router.add_post('/v1/chat/completions', upstream)
        pr, pu = await start(provider)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self.start_runtime(pu, location='local')
        self._create_instance(app, ident='a1')
        self._create_instance(app, ident='a2')

        # Occupy local pool with a1, then queue a2 and stop a2 while queued.
        async def post(ident):
            async with self.http.post(
                url + '/v1/chat/completions',
                json={'stream': True, 'messages': [{'role': 'user', 'content': ident}]},
                headers=self._auth(app, ident),
            ) as resp:
                return resp.status, await resp.text()

        t1 = asyncio.create_task(post('a1'))
        await asyncio.wait_for(started.wait(), 5)
        t2 = asyncio.create_task(post('a2'))
        async with asyncio.timeout(2):
            while len(app['service']['inflight']) < 2:
                await asyncio.sleep(0)
        await service.control(app['service'], 'a2', 'stop')
        release.set()
        (s1, _), (s2, _) = await asyncio.gather(t1, t2)
        self.assertEqual(s1, 200)
        self.assertEqual(s2, 403)


if __name__ == '__main__':
    unittest.main()

    async def test_native_close_after_finish_is_complete_not_a_retry(self):
        app, _, url = await self.start_runtime('http://generated')
        self._create_instance(app)
        original = web.StreamResponse.write
        async def closing_after_finish(response, data):
            if data == b'\n':raise ConnectionResetError('generated consumer finished')
            return await original(response, data)
        async def forward(backend, body, emit):
            await emit(_sse_chunk('generated output'))
            await emit(_sse_chunk(finish='stop'))
            await emit(b'\n')
        with patch.object(service.model, 'forward', side_effect=forward), patch.object(web.StreamResponse, 'write', closing_after_finish):
            async with self.http.post(url+'/v1/chat/completions',json={'stream':True,'messages':[{'role':'user','content':'generated input'}]},headers=self._auth(app)) as response:
                await response.read()
        with store.connect(app['service']['root']) as db:
            observations=store.all_records(db,'inference');measurements=store.all_records(db,'metrics')
        self.assertEqual([x['state'] for x in observations],['complete'])
        self.assertEqual([x['state'] for x in measurements],['complete'])
        self.assertNotIn('last_error', observations[0])
