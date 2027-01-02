"""Vision request-mode turns must not block forever on KV-pool kept states."""
import asyncio
import json
import math
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cointos import dashboard
from cointos_scheduler import service, store
from tests.scheduler.test_inference_recovery import InferenceHTTPFixture, _sse_chunk


class VisionTelemetryTests(InferenceHTTPFixture):
    async def test_image_history_progress_reaches_paired_chart_only(self):
        app, _, url = await self.start_runtime('http://unused', location='local')
        svc = app['service']
        svc['config']['backends']['fixture'].update(
            mode='step', adapter='cointos_scheduler.control_socket',
            model='Qwen3.8-Flash-Next-Halogen', pool='local-gpu')
        self._create_instance(app)
        meter = svc['throughput']
        meter.clock = lambda: 1000.0
        meter.record_prefill('previous', 7, seconds=1)
        meter.set_phase('previous', None)
        samples, readings = [], []
        output = _sse_chunk('ok') + _sse_chunk(finish='stop') + b'data: [DONE]\n\n'

        async def forward(backend, body, emit):
            self.assertEqual(backend['mode'], 'request')
            self.assertTrue(body['return_progress'])
            for processed, ms in [(40, 0), (60, 20), (90, 30)]:
                progress = dict(processed=processed, cache=40, total=90, time_ms=ms)
                await emit(('data: ' + json.dumps(dict(prompt_progress=progress, choices=[]))
                            + '\n\n').encode())
                state = meter.state()
                readings.append(state.get('prefill_reading'))
                samples.append((dashboard._chart_sample(state), state.get('prefill', {}).get('agent1')))
            await emit(output)
            samples.append((dashboard._chart_sample(meter.state()), None))

        messages = [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}}]},
            {'role': 'assistant', 'content': 'Image received.'},
            {'role': 'user', 'content': 'Describe it.'}]
        with patch.object(service.model, 'forward', side_effect=forward):
            async with self.http.post(url + '/v1/chat/completions', headers=self._auth(app),
                                      json={'stream': True, 'messages': messages}) as response:
                wire = await response.read()
                self.assertEqual(response.status, 200, wire)
        self.assertNotIn(b'prompt_progress', wire)
        self.assertIn(output, wire)
        with store.transaction(svc['root']) as db:
            receipts = ''.join(e['data']['chunk'] for e in store.events(db, kind='chunk'))
        self.assertEqual(receipts.encode(), wire)
        self.assertIsNone(samples[0][1])
        self.assertEqual(readings, [7, 1000, 3000])
        # The chart includes the previous owner's residual and retains its EMA
        # after decode starts, even though the instantaneous prefill has ended.
        final = round(1007 + 3000 * (1 - math.exp(-.010 / meter.tau)), 3)
        self.assertEqual([s['prefill_tps'] for s, _ in samples], [7, 1007, final, final])
        self.assertEqual([(p['position'], p['total']) for _, p in samples[1:3]], [(60, 90), (90, 90)])
        self.assertGreater(samples[-1][0]['decode_tps'], 0)


class LocalRequestStallTests(unittest.IsolatedAsyncioTestCase):
    def _job(self, chunks):
        async def emit(data):
            chunks.append(data)

        backend = dict(location='local', mode='request',
                       adapter='cointos_scheduler.control_socket',
                       url='http://127.0.0.1:8731/v1', pool='local-gpu',
                       namespace='cointel')
        job = dict(id='job-1', owner='event_1', backend=backend,
                   body={'stream': True, 'messages': []}, emit=emit, observe=Mock())
        return job

    async def test_stalled_request_releases_resident_and_hides_progress_frames(self):
        svc = dict(config={'local_request_stall_evict_seconds': 0.02})
        chunks, seen = [], []

        async def forward(backend, body, emit):
            seen.append((backend, body))
            await emit(b'data: {"choices":[],"prompt_progress":{"processed":0,"total":10,"cache":0}}\n\n')
            await emit(b': keepalive\n\n')
            await asyncio.sleep(0.08)
            await emit(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')

        with patch.object(service.model, 'forward', side_effect=forward), \
             patch.object(service.cache_snapshots, 'release_idle_resident',
                          new=AsyncMock(return_value=False)) as idle, \
             patch.object(service.cache_snapshots, 'release_inactive_resident',
                          new=AsyncMock(return_value=True)) as inactive:
            await service._forward_request_mode(svc, 'local-gpu', self._job(chunks))

        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][1].get('return_progress'))
        self.assertTrue(seen[0][0]['url'].endswith('/v1'))
        self.assertTrue(idle.await_count >= 1)
        self.assertTrue(inactive.await_count >= 1)
        control_backend = inactive.await_args.args[1]
        self.assertEqual(control_backend['url'], 'http://127.0.0.1:8731')
        self.assertEqual(inactive.await_args.args[2], set())
        self.assertEqual(inactive.await_args.args[3], 'event_1')
        output = b''.join(chunks)
        self.assertNotIn(b'prompt_progress', output)
        self.assertIn(b'keepalive', output)
        self.assertIn(b'"content":"ok"', output)

    async def test_prompt_progress_keeps_watchdog_from_evicting_residents(self):
        svc = dict(config={'local_request_stall_evict_seconds': 0.2})
        chunks = []

        async def forward(backend, body, emit):
            for processed in range(5):
                await emit(('data: {"choices":[],"prompt_progress":{"processed":%d,'
                            '"total":100,"cache":0}}\n\n' % (processed * 2048)).encode())
                await asyncio.sleep(0.005)
            await emit(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')

        with patch.object(service.model, 'forward', side_effect=forward), \
             patch.object(service.cache_snapshots, 'release_idle_resident',
                          new=AsyncMock(return_value=False)) as idle, \
             patch.object(service.cache_snapshots, 'release_inactive_resident',
                          new=AsyncMock(return_value=True)) as inactive:
            await service._forward_request_mode(svc, 'local-gpu', self._job(chunks))

        self.assertEqual(idle.await_count, 0)
        self.assertEqual(inactive.await_count, 0)

    async def test_non_stream_request_does_not_add_progress_or_watchdog(self):
        svc = dict(config={'local_request_stall_evict_seconds': 0.01})
        chunks = []
        job = self._job(chunks)
        job['body'] = {'stream': False, 'messages': []}
        seen = []

        async def forward(backend, body, emit):
            seen.append(body)
            await emit(b'{"choices":[{"message":{"content":"ok"}}]}')

        with patch.object(service.model, 'forward', side_effect=forward), \
             patch.object(service.cache_snapshots, 'release_inactive_resident',
                          new=AsyncMock(return_value=True)) as inactive:
            await service._forward_request_mode(svc, 'local-gpu', job)

        self.assertEqual(seen, [{'stream': False, 'messages': []}])
        self.assertEqual(inactive.await_count, 0)
