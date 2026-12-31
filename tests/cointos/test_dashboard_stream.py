"""The dashboard relays the scheduler's pushed decode throughput without polling it."""
import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch

import pytest
from aiohttp import ClientSession, web

from cointos import dashboard, service, storage as dbs
from tests.cointos.test_events import start


async def next_event(response):
    """Return (event name, data) for the next server-sent event, skipping comments."""
    name = 'message'
    while True:
        line = (await asyncio.wait_for(response.content.readline(), 1.0)).decode().rstrip('\n')
        if line.startswith('event: '):
            name = line[7:]
        elif line.startswith('data: '):
            return name, json.loads(line[6:])


class DashboardStream(unittest.IsolatedAsyncioTestCase):
    async def test_relay_whitelists_frames_and_reports_offline_while_the_scheduler_stream_is_down(self):
        seen = []

        async def upstream(request):
            seen.append(request.headers.get('Authorization'))
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            frame = {'tau_seconds': 2.0, 'now': 1000.0, 'prompt': 'PRIVATE_PROMPT',
                     'instances': {'inst-a': {'tokens': 40.0, 'at': 999.5, 'text': 'PRIVATE_TEXT'},
                                   'inst-bad': {'tokens': 'many', 'at': 999.0}, '': {'tokens': 1.0, 'at': 1.0}}}
            await response.write(('data: ' + json.dumps(frame) + '\n\n').encode())
            await response.write(b': keepalive\n\n')
            return response

        sched = web.Application()
        sched.router.add_get('/telemetry/stream', upstream)
        sched_runner, sched_url = await start(sched)
        state = {'config': {'scheduler_url': sched_url}, 'runtime_token': 'runtime-secret'}
        app = web.Application()
        app.router.add_get('/dashboard/stream', lambda request: dashboard.stream(state, request))
        runner, url = await start(app)
        try:
            with patch.object(dashboard, '_STREAM_RETRY_MIN', 0.01):
                async with ClientSession() as http:
                    async with http.get(url + '/dashboard/stream') as response:
                        self.assertEqual(response.headers['Content-Type'], 'text/event-stream')
                        name, data = await next_event(response)
                        self.assertEqual(name, 'message')
                        import math
                        expected_tps = round(40.0 * math.exp(-0.5 / 2.0) / 2.0, 3)
                        self.assertEqual(data, {
                            'tau_seconds': 2.0,
                            'now': 1000.0,
                            'decoding': False,
                            'prefilling': False,
                            'decode_tps': expected_tps,
                            'prefill_tps': 0.0,
                            'instances': {'inst-a': {'tps': expected_tps, 'tokens_over_tau_window': 40.0, 'at': 999.5}},
                        })
                        # Stale non-active slices decay properly so alternating agents never double-count GPU speed.
                        decayed_sample = dashboard._throughput_view({
                            'tau_seconds': 2.0, 'now': 1004.0,
                            'instances': {'inst-a': {'tokens': 40.0, 'at': 1000.0}},
                        })
                        self.assertAlmostEqual(decayed_sample['decode_tps'], round(40.0 * math.exp(-2.0) / 2.0, 3), places=3)
                        idle_view = dashboard._throughput_view({
                            'tau_seconds': 2.0, 'now': 1060.0, 'instances': {},
                        })
                        self.assertEqual(idle_view['decode_tps'], 0.0)
                        self.assertEqual(idle_view['prefill_tps'], 0.0)
                        name, _ = await next_event(response)
                        self.assertEqual(name, 'offline')
                        name, data = await next_event(response)
                        self.assertEqual((name, data['instances']['inst-a']['tokens_over_tau_window']), ('message', 40.0))
            self.assertGreaterEqual(len(seen), 2)
            self.assertEqual(seen[0], 'Bearer runtime-secret')
        finally:
            await runner.cleanup()
            await sched_runner.cleanup()

    async def test_relay_forwards_scheduler_activity_wakes(self):
        release = asyncio.Event()
        async def upstream(request):
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await response.write(b'event: activity\ndata: {}\n\n')
            await release.wait()
            return response

        sched = web.Application()
        sched.router.add_get('/telemetry/stream', upstream)
        sched_runner, sched_url = await start(sched)
        state = {'config': {'scheduler_url': sched_url}, 'runtime_token': 'runtime-secret', 'closing': False}
        app = web.Application()
        app.router.add_get('/dashboard/stream', lambda request: dashboard.stream(state, request))
        runner, url = await start(app)
        try:
            async with ClientSession() as http:
                async with http.get(url + '/dashboard/stream') as response:
                    self.assertEqual(await next_event(response), ('activity', {}))
        finally:
            state['closing'] = True
            release.set()
            await runner.cleanup()
            await sched_runner.cleanup()

    async def test_snapshot_and_rollback_do_not_trigger_refresh(self):
        with tempfile.TemporaryDirectory() as root:
            dbs.initialize(root)
            watcher = dbs.CommitWatcher(root).start()
            self.addCleanup(watcher.close)
            dirty = watcher.subscribe()
            dashboard._read_snapshot_db(root)
            with self.assertRaises(ValueError):
                with dbs.transaction(root) as db:
                    dbs.put(db, 'sources', 'test', {'id': 'test'})
                    raise ValueError()
            watcher._on_readable()
            self.assertFalse(dirty.is_set())
            with dbs.transaction(root) as db:
                dbs.put(db, 'sources', 'test', {'id': 'test'})
            await asyncio.wait_for(dirty.wait(), 1)
            dirty.clear()
            dashboard._read_snapshot_db(root)
            watcher._on_readable()
            self.assertFalse(dirty.is_set())
            watcher.close()

    @pytest.mark.slow  # Waits out the dashboard's deliberate 0.25s commit debounce before the state wake arrives.
    async def test_upper_database_commit_pushes_a_state_wake(self):
        release = asyncio.Event()

        async def upstream(request):
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await release.wait()
            return response

        sched = web.Application()
        sched.router.add_get('/telemetry/stream', upstream)
        sched_runner, sched_url = await start(sched)
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(directory)
            state = {'root': root, 'config': {'scheduler_url': sched_url},
                     'runtime_token': 'runtime-secret', 'closing': False}
            app = web.Application()
            app.router.add_get('/dashboard/stream', lambda request: dashboard.stream(state, request))
            runner, url = await start(app)
            try:
                async with ClientSession() as http:
                    async with http.get(url + '/dashboard/stream') as response:
                        for _ in range(500):
                            watcher = state.get('storage_watcher')
                            if watcher and watcher._subscribers:
                                break
                            await asyncio.sleep(.01)
                        self.assertTrue(state.get('storage_watcher'), 'stream did not subscribe to upper commits')
                        with dbs.transaction(root) as db:
                            dbs.put(db, 'identities', 'alpha', {'id': 'alpha', 'state': 'active'})
                        self.assertEqual(await next_event(response), ('state', {}))
            finally:
                release.set()
                state['closing'] = True
                await runner.cleanup()
                await sched_runner.cleanup()
                dbs.close_watcher(state)

    async def test_service_close_ends_a_relay_parked_on_the_upstream_stream(self):
        """A restart must not wait out the 45s upstream read or retry backoff."""
        release = asyncio.Event()

        async def upstream(request):
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await release.wait()  # connected, but never sends a frame
            return response

        sched = web.Application()
        sched.router.add_get('/telemetry/stream', upstream)
        sched_runner, sched_url = await start(sched)
        state = {'config': {'scheduler_url': sched_url}, 'runtime_token': 'runtime-secret', 'closing': False}
        app = web.Application()
        app.router.add_get('/dashboard/stream', lambda request: dashboard.stream(state, request))
        runner, url = await start(app)
        try:
            async with ClientSession() as http:
                response = await http.get(url + '/dashboard/stream')
                for _ in range(500):
                    if state.get('stream_tasks'):
                        break
                    await asyncio.sleep(.01)
                self.assertTrue(state['stream_tasks'], 'relay did not register itself for shutdown')
                await service.close_service(state)
                async def drain():
                    while chunk := await response.content.read(65536):
                        pass
                await asyncio.wait_for(drain(), 2.0)
                self.assertTrue(response.content.at_eof())
        finally:
            release.set()
            await runner.cleanup()
            await sched_runner.cleanup()


if __name__ == '__main__':
    unittest.main()
