"""Vision request-mode turns must not block forever on KV-pool kept states."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from cointos_scheduler import service


class LocalRequestStallTests(unittest.IsolatedAsyncioTestCase):
    def _job(self, chunks):
        async def emit(data):
            chunks.append(data)

        backend = dict(location='local', mode='request',
                       adapter='cointos_scheduler.control_socket',
                       url='http://127.0.0.1:8731/v1', pool='local-gpu',
                       namespace='cointel')
        job = dict(id='job-1', owner='event_1', backend=backend,
                   body={'stream': True, 'messages': []}, emit=emit)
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
