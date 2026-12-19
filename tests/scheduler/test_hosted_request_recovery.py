"""Focused qualification of hosted request-mode recovery with generated HTTP providers."""
import pytest
import asyncio
import contextlib
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web

from cointos_scheduler import model, service, store, worker
from tests.scheduler.test_injection_boundaries import chunk
from tests.scheduler.test_runtime import start
from tests.scheduler.test_worker_recovery import _add_request, _setup_instance


class HostedRequestRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='hosted-request-recovery-')
        self.root = Path(self.temp.name) / 'state'
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.addCleanup(self.temp.cleanup)

    async def _start_runtime(self, provider_url, extra_config=None):
        config = {
            'poll_seconds': 0.02,
            'retry_base_seconds': 0.01,
            'retry_max_seconds': 0.5,
            'inference_retry_attempts': 4,
            'backends': {
                'hosted': {
                    'mode': 'request',
                    'location': 'hosted',
                    'url': provider_url + '/v1',
                    'model': 'generated-hosted-model',
                },
            },
            **(extra_config or {}),
        }
        app = service.application(self.root, config, 'http://generated')
        runner, url = await start(app)
        app['service']['url'] = url
        store.atomic_json(self.root / 'controller.json', {'url': url, 'config': app['service']['config']})
        self.addAsyncCleanup(runner.cleanup)
        return app, runner, url

    def _create_instance(self, app, ident='agent1'):
        with patch.object(service, 'ensure_worker'):
            return service.create(app['service'], {
                'id': ident,
                'backend': 'hosted',
                'station': {'directory': str(self.work), 'tools': []},
            })

    def _auth(self, app, ident='agent1'):
        return {'Authorization': 'Bearer ' + service.instance_token(app['service'], ident)}

    async def interrupt_retry(self, task_body, state, ident, action):
        paced = service._sleep_paced
        waiting = asyncio.Event()

        async def observe(*args):
            waiting.set()
            return await paced(*args)

        with patch.object(service, '_sleep_paced', observe):
            task = asyncio.create_task(task_body())
            await asyncio.wait_for(waiting.wait(), 2)
            await service.control(state, ident, action)
            return await asyncio.wait_for(task, 2)

    async def test_hosted_429_and_503_recover_with_paced_retries_no_manual_resume(self):
        timestamps = []

        async def provider(request):
            await request.json()
            timestamps.append(time.monotonic())
            attempt = len(timestamps)
            if attempt == 1:
                return web.json_response(
                    {'error': {'message': 'rate limited'}},
                    status=429,
                    headers={'Retry-After': '0.02'},
                )
            if attempt == 2:
                return web.Response(status=503, text='temporarily unavailable')
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'Hosted 429+503 recovered.'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self._start_runtime(pu)
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'hosted retry test'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.text()
        self.assertIn('Hosted 429+503 recovered.', body)
        self.assertIn('[DONE]', body)
        self.assertEqual(len(timestamps), 3)
        # First retry must honor Retry-After pacing (0.02s); second retry must also pace.
        self.assertGreaterEqual(timestamps[1] - timestamps[0], 0.02)
        self.assertGreaterEqual(timestamps[2] - timestamps[1], 0.015)

        with contextlib.closing(store.connect(self.root)) as db:
            err_events = store.events(db, 'agent1', kind='inference.error')
            records = store.all_records(db, 'inference')
        self.assertEqual(len(err_events), 2)
        self.assertTrue(all(e['data']['transient'] and e['data']['retrying'] for e in err_events))
        self.assertEqual([r['state'] for r in records], ['complete'])

        # Subsequent replay serves cached chunks without calling upstream again.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn('Hosted 429+503 recovered.', await resp.text())
        self.assertEqual(len(timestamps), 3)

    @pytest.mark.slow
    async def test_hosted_stream_interruption_recovers_automatically_with_real_pidfd_worker(self):
        # Part 1: Generated HTTP provider truncates SSE stream before [DONE].
        calls = 0

        async def provider(request):
            nonlocal calls
            await request.json()
            calls += 1
            if calls == 1:
                return web.Response(
                    body=chunk({'role': 'assistant', 'content': 'truncated-hosted-fragment'}),
                    content_type='text/event-stream',
                )
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'clean-hosted-recovery'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self._start_runtime(pu)
        self._create_instance(app)

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'stream drop test'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            first_text = await resp.text()
        self.assertIn('truncated-hosted-fragment', first_text)
        self.assertIn('interrupted', first_text)
        with contextlib.closing(store.connect(self.root)) as db:
            recs = store.all_records(db, 'inference')
        self.assertEqual([r['state'] for r in recs], ['uncertain'])

        # Automatic retry with identical payload recovers cleanly without manual resume.
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app)) as resp:
            self.assertEqual(resp.status, 200)
            second_text = await resp.text()
        self.assertIn('clean-hosted-recovery', second_text)
        self.assertIn('[DONE]', second_text)
        self.assertNotIn('truncated-hosted-fragment', second_text)
        self.assertEqual(calls, 2)

        # Part 2: Real child process (process_fd >= 0) + wake_fd >= 0 must wake on retry_at
        # without any manual resume or DB commit.
        with tempfile.TemporaryDirectory(prefix='hosted-worker-pidfd-') as wtmp:
            wroot, inst = _setup_instance(Path(wtmp), 'hosted-pidfd', poll_seconds=0.03)
            _add_request(wroot, 'hosted-pidfd', 'req-1', 'Recover after hosted stream drop')
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
            done_evt = threading.Event()
            messages = []
            synthetics = []

            def fake_native(u, pw, action, body=None, method=None, **kwargs):
                if action.endswith('/prompt'):
                    messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                    messages.append({'type': 'assistant', 'finish': 'error', 'error': {'message': 'hosted stream truncated'}})
                    return {}
                if action.endswith('/synthetic'):
                    synthetics.append(body)
                    messages.append({'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'recovered'}]})
                    return {}
                if action.endswith('/export'):
                    return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
                return {}

            def fake_recover(u, pw, sess):
                synthetics.append({'session': sess, 'resume': True})
                messages.append({'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'recovered'}]})

            def run_worker():
                try:
                    with patch.dict(os.environ, {'COINTOS_SCHEDULER_INSTANCE_TOKEN': 'generated-token'}), patch('cointos_scheduler.worker.launch', return_value=(child, 'http://127.0.0.1:9991', {})), \
                         patch('cointos_scheduler.worker.native', side_effect=fake_native), \
                         patch('cointos_scheduler.worker.recover', side_effect=fake_recover), \
                         patch('cointos_scheduler.worker.observe', return_value=None):
                        worker.work(wroot, 'hosted-pidfd')
                finally:
                    done_evt.set()

            thread = threading.Thread(target=run_worker, daemon=True)
            try:
                thread.start()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with contextlib.closing(store.connect(wroot)) as db:
                        req = store.require(db, 'requests', 'req-1')
                    if req['state'] == 'complete':
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(req['state'], 'complete')
                self.assertEqual(len(synthetics), 1)
            finally:
                with contextlib.suppress(Exception):
                    with store.transaction(wroot) as db:
                        cur = store.require(db, 'instances', 'hosted-pidfd')
                        cur['state'] = 'stopped'
                        store.put(db, 'instances', 'hosted-pidfd', cur)
                with contextlib.suppress(OSError):
                    child.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=2)
                if child.poll() is None:
                    with contextlib.suppress(OSError):
                        child.kill()
                thread.join(timeout=5)
                done_evt.set()

    async def test_explicit_pause_and_stop_holds_remain_authoritative_during_hosted_retry(self):
        for action in ('pause', 'stop'):
            with self.subTest(hold=action):
                calls = 0

                async def provider(request):
                    nonlocal calls
                    await request.json()
                    calls += 1
                    return web.json_response(
                        {'error': {'message': 'rate limited'}},
                        status=429,
                        headers={'Retry-After': '0.4'},
                    )

                upstream = web.Application()
                upstream.router.add_post('/v1/chat/completions', provider)
                pr, pu = await start(upstream)
                ident = f'hold-{action}'
                app, runner, url = await self._start_runtime(pu, extra_config={'retry_max_seconds': 1.0})
                self._create_instance(app, ident=ident)
                payload = {'stream': True, 'messages': [{'role': 'user', 'content': f'hold test {action}'}]}
                try:
                    async def post():
                        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app, ident)) as resp:
                            return resp.status, await resp.text()

                    status, _ = await self.interrupt_retry(post, app['service'], ident, action)
                    self.assertEqual(status, 403)
                    self.assertEqual(calls, 1)

                    # Subsequent request while held must also be rejected with 403.
                    status2, _ = await post()
                    self.assertEqual(status2, 403)
                    self.assertEqual(calls, 1)
                finally:
                    await runner.cleanup()
                    await pr.cleanup()

    async def test_controller_replacement_retains_accepted_input_and_completed_tool_effects(self):
        seen_payloads = []

        async def provider(request):
            body = await request.json()
            seen_payloads.append(body)
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'Continued after controller replacement.'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)

        # Controller 1 accepts inputs and has an in-flight inference carrying a completed native tool effect.
        app1, runner1, _ = await self._start_runtime(pu)
        inst = self._create_instance(app1, ident='replace1')
        with patch.object(service, 'ensure_worker'):
            service.submit_input(app1['service'], 'replace1', {'id': 'req-1', 'text': 'Initial accepted input'})
            service.submit_input(app1['service'], 'replace1', {'id': 'req-2', 'text': 'Queued follow-up input'})

        payload = {
            'stream': True,
            'messages': [
                {'role': 'user', 'content': 'Initial accepted input'},
                {
                    'role': 'assistant',
                    'content': '',
                    'tool_calls': [{'id': 'call-1', 'type': 'function', 'function': {'name': 'write_receipt', 'arguments': '{"k":"v"}'}}],
                },
                {'role': 'tool', 'tool_call_id': 'call-1', 'content': 'completed-tool-receipt-42'},
            ],
        }
        canonical_body = {**payload, 'user': inst['id'], 'runtime_instance': inst['id']}
        ident = store.digest([inst['id'], 'req-1', inst['generation'], canonical_body])
        with store.transaction(self.root) as db:
            cur = store.require(db, 'instances', 'replace1')
            cur['active_request'] = 'req-1'
            store.put(db, 'instances', 'replace1', cur)
            r1 = store.require(db, 'requests', 'req-1')
            r1['state'] = 'running'
            store.put(db, 'requests', 'req-1', r1)
            store.put(db, 'inference', ident, {'id': ident, 'instance': 'replace1', 'state': 'running', 'native': None})

        # Replace Controller 1 with Controller 2 on the same state root.
        await runner1.cleanup()
        with patch.object(service, 'ensure_worker'):
            app2, _, url2 = await self._start_runtime(pu)

        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(store.require(db, 'inference', ident)['state'], 'uncertain')
            self.assertEqual(store.require(db, 'requests', 'req-1')['text'], 'Initial accepted input')
            self.assertEqual(store.require(db, 'requests', 'req-2')['text'], 'Queued follow-up input')
            self.assertEqual(store.require(db, 'requests', 'req-2')['state'], 'queued')

        # Retrying on Controller 2 recovers automatically with no manual resume and preserves the tool effect.
        async with self.http.post(url2 + '/v1/chat/completions', json=payload, headers=self._auth(app2, 'replace1')) as resp:
            self.assertEqual(resp.status, 200)
            text = await resp.text()
        self.assertIn('Continued after controller replacement.', text)
        self.assertIn('[DONE]', text)
        self.assertEqual(len(seen_payloads), 1)
        tool_msgs = [m for m in seen_payloads[0]['messages'] if m.get('role') == 'tool']
        self.assertEqual(len(tool_msgs), 1)
        self.assertEqual(tool_msgs[0]['content'], 'completed-tool-receipt-42')

    async def test_hosted_event_admission_obeys_response_boundary_and_delivers_after_finish(self):
        first_chunk_sent = asyncio.Event()
        admitted = asyncio.Event()
        continued = asyncio.Event()
        release_finish = asyncio.Event()
        seen = []

        async def provider(request):
            body = await request.json()
            seen.append(body)
            if len(seen) == 1:
                response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
                await response.prepare(request)
                await response.write(chunk({'role': 'assistant', 'content': 'Hosted part 1 '}))
                first_chunk_sent.set()
                await admitted.wait()
                await response.write(chunk({'content': 'and '}))
                await release_finish.wait()
                await response.write(chunk({'content': 'part 2.'}))
                await response.write(chunk(finish='stop'))
                await response.write(b'data: [DONE]\n\n')
                return response
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'Saw admitted event after boundary.'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self._start_runtime(pu)
        self._create_instance(app, ident='boundary1')

        try:
            with patch.object(service, 'ensure_worker'):
                service.submit_input(app['service'], 'boundary1', {'id': 'root', 'text': 'initial hosted task'})
            with store.transaction(self.root) as db:
                inst = store.require(db, 'instances', 'boundary1')
                inst['active_request'] = 'root'
                store.put(db, 'instances', 'boundary1', inst)
                req = store.require(db, 'requests', 'root')
                req['state'] = 'running'
                store.put(db, 'requests', 'root', req)

            async def post(messages):
                async with self.http.post(
                    url + '/v1/chat/completions',
                    json={'stream': True, 'messages': messages},
                    headers=self._auth(app, 'boundary1'),
                ) as resp:
                    if not release_finish.is_set():
                        prefix = await resp.content.readuntil(b'and ')
                        self.assertIn(b'and ', prefix)
                        continued.set()
                        return resp.status, prefix.decode() + await resp.text()
                    return resp.status, await resp.text()

            task = asyncio.create_task(post([{'role': 'user', 'content': 'initial hosted task'}]))
            await asyncio.wait_for(first_chunk_sent.wait(), 5)

            # Admit an incoming event while hosted provider is mid-stream.
            with patch.object(service, 'ensure_worker'):
                service.submit_input(app['service'], 'boundary1', {'id': 'incoming', 'text': 'admitted event'})
            with store.transaction(self.root) as db:
                inc = store.require(db, 'requests', 'incoming')
                inc.update(state='running', admitted_at=time.time())
                store.put(db, 'requests', 'incoming', inc)

            # Hosted backend must NOT cut the provider stream before its response boundary.
            admitted.set()
            await asyncio.wait_for(continued.wait(), 2)
            self.assertTrue(app['service']['inflight'])
            self.assertFalse(task.done())
            release_finish.set()
            status1, text1 = await asyncio.wait_for(task, 5)
            self.assertEqual(status1, 200)
            self.assertIn('Hosted part 1 ', text1)
            self.assertIn('and ', text1)
            self.assertIn('part 2.', text1)
            self.assertIn('[DONE]', text1)
            with contextlib.closing(store.connect(self.root)) as db:
                self.assertFalse(any(e['kind'] == 'context.injected' for e in store.events(db, 'boundary1')))

            # Next turn after the hosted response boundary carries the admitted event.
            status2, text2 = await post([
                {'role': 'user', 'content': 'initial hosted task'},
                {'role': 'assistant', 'content': 'Hosted part 1 and part 2.'},
                {'role': 'user', 'content': 'admitted event'},
            ])
            self.assertEqual(status2, 200)
            self.assertIn('Saw admitted event after boundary.', text2)
            self.assertEqual(seen[-1]['messages'][-1]['content'], 'admitted event')
        finally:
            admitted.set()
            release_finish.set()


    async def test_provider_retry_after_above_retry_max_seconds_is_respected_and_interruptible_by_hold(self):
        timestamps = []
        hold_calls = 0

        async def provider(request):
            nonlocal hold_calls
            body = await request.json()
            if body['messages'][0]['content'] == 'hold during long hint':
                hold_calls += 1
                return web.json_response(
                    {'error': {'message': 'rate limited'}},
                    status=429,
                    headers={'Retry-After': '5.0'},
                )
            timestamps.append(time.monotonic())
            if len(timestamps) == 1:
                return web.json_response(
                    {'error': {'message': 'rate limited'}},
                    status=429,
                    headers={'Retry-After': '0.025'},
                )
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'Honored large Retry-After.'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self._start_runtime(pu, extra_config={
            'retry_base_seconds': 0.01,
            'retry_max_seconds': 0.01,
        })
        self._create_instance(app, ident='hint-gt-max')
        self._create_instance(app, ident='hint-hold')

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'retry-after above max'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app, 'hint-gt-max')) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.text()
        self.assertIn('Honored large Retry-After.', body)
        self.assertEqual(len(timestamps), 2)
        self.assertGreaterEqual(timestamps[1] - timestamps[0], 0.025)
        with contextlib.closing(store.connect(self.root)) as db:
            err_events = store.events(db, 'hint-gt-max', kind='inference.error')
        self.assertEqual(len(err_events), 1)
        self.assertGreaterEqual(err_events[0]['data']['retry_after'], 0.025)

        # A large provider Retry-After remains interruptible by an explicit hold.
        async def post_hold():
            async with self.http.post(
                url + '/v1/chat/completions',
                json={'stream': True, 'messages': [{'role': 'user', 'content': 'hold during long hint'}]},
                headers=self._auth(app, 'hint-hold'),
            ) as resp:
                return resp.status, await resp.text()
        started = time.monotonic()
        status, _ = await self.interrupt_retry(post_hold, app['service'], 'hint-hold', 'pause')
        self.assertEqual(status, 403)
        self.assertEqual(hold_calls, 1)
        self.assertLess(time.monotonic() - started, 1.5)

    async def test_malformed_and_nonfinite_retry_after_headers_are_ignored_safely(self):
        for bad in (None, '', '   ', 'not-a-date', 'nan', 'NaN', 'inf', '+inf', '-inf', 'Infinity', '-1', '-0.5'):
            self.assertIsNone(model._retry_after(bad), f'expected None for {bad!r}')
        self.assertEqual(model._retry_after('0'), 0.0)
        self.assertEqual(model._retry_after('0.25'), 0.25)

        bad_headers = ['inf', 'nan', 'not-a-date']
        calls = 0

        async def provider(request):
            nonlocal calls
            await request.json()
            calls += 1
            if calls <= len(bad_headers):
                return web.json_response(
                    {'error': {'message': 'rate limited'}},
                    status=429,
                    headers={'Retry-After': bad_headers[calls - 1]},
                )
            return web.Response(
                body=chunk({'role': 'assistant', 'content': 'Recovered after malformed Retry-After.'})
                + chunk(finish='stop')
                + b'data: [DONE]\n\n',
                content_type='text/event-stream',
            )

        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', provider)
        pr, pu = await start(upstream)
        self.addAsyncCleanup(pr.cleanup)
        app, _, url = await self._start_runtime(pu, extra_config={
            'retry_base_seconds': 0.01,
            'retry_max_seconds': 0.01,
            'inference_retry_attempts': 4,
        })
        self._create_instance(app, ident='bad-retry-after')

        payload = {'stream': True, 'messages': [{'role': 'user', 'content': 'malformed retry-after'}]}
        async with self.http.post(url + '/v1/chat/completions', json=payload, headers=self._auth(app, 'bad-retry-after')) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.text()
        self.assertIn('Recovered after malformed Retry-After.', body)
        self.assertEqual(calls, 4)
        with contextlib.closing(store.connect(self.root)) as db:
            err_events = store.events(db, 'bad-retry-after', kind='inference.error')
        self.assertEqual(len(err_events), 3)
        for event in err_events:
            delay = event['data']['retry_after']
            self.assertTrue(math.isfinite(delay))
            self.assertGreater(delay, 0.0)
            self.assertLessEqual(delay, 0.01)

@pytest.mark.slow
class NativeHostedRequestRecovery(unittest.IsolatedAsyncioTestCase):
    """Real-host native fixture (no GPU required); skips when OpenCode binary is confined."""

    @unittest.skipUnless((Path.home() / '.opencode/bin/opencode').is_file(), 'native OpenCode unavailable in confined environment')
    async def test_native_hosted_429_503_and_stream_drop_auto_recovers_without_resume(self):
        with tempfile.TemporaryDirectory(prefix='native-hosted-recovery-') as temp:
            root = Path(temp)
            workspace = root / 'work'
            workspace.mkdir()
            calls = []

            async def provider(request):
                calls.append(await request.json())
                if len(calls) == 1:
                    return web.json_response({'error': {'message': 'rate limited'}}, status=429, headers={'Retry-After': '0.05'})
                if len(calls) == 2:
                    return web.Response(body=chunk({'role': 'assistant', 'content': 'partial hosted stream'}), content_type='text/event-stream')
                return web.Response(
                    body=chunk({'role': 'assistant', 'content': 'Native hosted recovery complete.'})
                    + chunk(finish='stop')
                    + b'data: [DONE]\n\n',
                    content_type='text/event-stream',
                )

            upstream = web.Application()
            upstream.router.add_post('/v1/chat/completions', provider)
            pr, pu = await start(upstream)
            config = {
                'poll_seconds': 0.03,
                'retry_base_seconds': 0.03,
                'retry_max_seconds': 0.2,
                'backends': {'hosted': {'mode': 'request', 'location': 'hosted', 'url': pu + '/v1', 'model': 'fixture'}},
            }
            app = service.application(root / 'state', config, 'http://generated')
            runner, url = await start(app)
            svc = app['service']
            svc['url'] = url
            store.atomic_json(root / 'state/controller.json', {'url': url, 'config': svc['config']})
            try:
                instance = service.create(svc, {'id': 'hosted-native', 'backend': 'hosted', 'station': {'directory': str(workspace), 'tools': []}})
                service.submit_input(svc, 'hosted-native', {'id': 'req-1', 'text': 'Generated hosted native recovery.'})
                req = None
                for _ in range(500):
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        current = store.require(db, 'instances', 'hosted-native')
                        req = store.require(db, 'requests', 'req-1')
                    if req['state'] == 'complete':
                        break
                    await asyncio.sleep(0.03)
                self.assertEqual(req['state'], 'complete')
                self.assertEqual(current['session'], instance['session'])
                self.assertGreaterEqual(len(calls), 3)
            finally:
                await service.control(svc, 'hosted-native', 'delete')
                await runner.cleanup()
                await pr.cleanup()


if __name__ == '__main__':
    unittest.main()
