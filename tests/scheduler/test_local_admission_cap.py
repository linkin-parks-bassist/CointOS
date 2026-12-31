"""Fast tests for the local concurrency cap, queueing and KV snapshot swapping."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from aiohttp import ClientSession

from cointos_scheduler import admission, control_socket, inference_control, service, snapshot_manager
from tests.scheduler.test_runtime import start


def _snapshot_manager(tmp: Path, budget: int = 4096) -> snapshot_manager.SnapshotManager:
    return snapshot_manager.SnapshotManager(tmp / 'ram', tmp / 'disk', budget_bytes=budget)


class LocalAdmissionCapTests(unittest.TestCase):
    def test_concurrency_cap_queues_excess_without_dropping(self):
        pool = admission.LocalAdmissionPool(max_concurrent=4)
        for index in range(4):
            self.assertTrue(pool.acquire(f'run-{index}').admitted)

        overflow = pool.acquire('run-4')
        self.assertFalse(overflow.admitted)
        self.assertTrue(overflow.queued)
        self.assertEqual(pool.status(), {
            'max_concurrent': 4,
            'active': 4,
            'queued': 1,
            'active_ids': ['run-0', 'run-1', 'run-2', 'run-3'],
            'queued_ids': ['run-4'],
        })

        promoted = pool.release('run-1')
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.request_id, 'run-4')
        self.assertTrue(promoted.admitted)
        status = pool.status()
        self.assertEqual(status['active'], 4)
        self.assertEqual(status['queued'], 0)
        self.assertEqual(set(status['active_ids']), {'run-0', 'run-2', 'run-3', 'run-4'})

    def test_queue_is_ordered_by_priority(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        pool.acquire('holder', priority=99)
        pool.acquire('low', priority=1)
        pool.acquire('mid', priority=2)
        pool.acquire('high', priority=9)
        pool.acquire('top', priority=30)

        self.assertEqual(pool.status()['queued_ids'], ['top', 'high', 'mid', 'low'])
        self.assertEqual(pool.release('holder').request_id, 'top')
        self.assertEqual(pool.release('top').request_id, 'high')
        self.assertEqual(pool.release('high').request_id, 'mid')
        self.assertEqual(pool.release('mid').request_id, 'low')

    def test_lower_priority_work_never_displaces_higher_priority(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        self.assertTrue(pool.acquire('important', priority=5).admitted)
        waiting = pool.acquire('background', priority=1, idle=True)
        self.assertTrue(waiting.queued)
        self.assertEqual(pool.status()['active_ids'], ['important'])
        self.assertEqual(pool.status()['queued_ids'], ['background'])

    def test_idle_slot_is_preferred_for_preemption(self):
        pool = admission.LocalAdmissionPool(max_concurrent=2)
        pool.acquire('busy', priority=1)
        pool.acquire('idle', priority=1, idle=True)
        result = pool.acquire('urgent', priority=2)
        self.assertTrue(result.admitted)
        self.assertEqual(result.evicted, ('idle',))
        self.assertEqual(pool.status()['active_ids'], ['busy', 'urgent'])

    def test_eviction_spills_kv_snapshot_to_disk_and_restores_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            pool = admission.LocalAdmissionPool(max_concurrent=1, snapshot_manager=manager)
            key = pool.snapshot_key('low')

            self.assertTrue(pool.acquire('low', priority=1, idle=True, snapshot=b'kv-low').admitted)
            result = pool.acquire('high', priority=5, snapshot=b'kv-high')
            self.assertTrue(result.admitted)
            self.assertEqual(result.evicted, ('low',))
            self.assertFalse(result.restored)

            # SSD tier holds the evicted prompt's KV state instead of losing it.
            tier, path = manager.locate(key)
            self.assertEqual(tier, 'disk')
            self.assertEqual(path.read_bytes(), b'kv-low')
            self.assertGreater(manager.telemetry()['disk_bytes'], 0)
            self.assertEqual(pool.status()['active_ids'], ['high'])

            pool.release('high')
            restored = pool.acquire('low', priority=1, idle=True)
            self.assertTrue(restored.admitted)
            self.assertTrue(restored.restored)
            self.assertEqual(restored.snapshot, b'kv-low')
            self.assertEqual(manager.locate(key)[0], 'ram')

    def test_queued_request_restores_snapshot_on_reentry(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            pool = admission.LocalAdmissionPool(max_concurrent=1, snapshot_manager=manager)

            pool.acquire('low', priority=1, idle=True, snapshot=b'low-state')
            pool.acquire('high', priority=4)
            self.assertEqual(manager.locate(pool.snapshot_key('low'))[0], 'disk')

            waiting = pool.acquire('low', priority=1, idle=True)
            self.assertTrue(waiting.queued)
            promoted = pool.release('high')
            self.assertEqual(promoted.request_id, 'low')
            self.assertTrue(promoted.restored)
            self.assertEqual(promoted.snapshot, b'low-state')

    def test_explicit_spill_and_restore_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            pool = admission.LocalAdmissionPool(max_concurrent=1, snapshot_manager=manager)
            pool.acquire('agent', snapshot=b'checkpoint')
            self.assertTrue(pool.spill('agent'))
            self.assertEqual(pool.status()['active'], 0)
            self.assertEqual(manager.locate(pool.snapshot_key('agent'))[0], 'disk')
            self.assertEqual(pool.restore('agent'), b'checkpoint')
            reentry = pool.acquire('agent')
            self.assertTrue(reentry.restored)
            self.assertEqual(reentry.snapshot, b'checkpoint')

    def test_invalid_requests_are_rejected(self):
        with self.assertRaises(ValueError):
            admission.LocalAdmissionPool(max_concurrent=0)
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        with self.assertRaises(ValueError):
            pool.acquire('', priority=1)
        with self.assertRaises(ValueError):
            pool.acquire('x', priority=0)
        with self.assertRaises(ValueError):
            pool.acquire('x', priority=-1)
        with self.assertRaises(ValueError):
            pool.acquire('x', priority=True)

    def test_update_tier_handles_lowering_and_raising_priority(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        pool.acquire('holder', priority=99)
        pool.acquire('a', priority=10)
        pool.acquire('b', priority=5)
        self.assertTrue(pool.update_tier('a', priority=1))
        self.assertEqual(pool.status()['queued_ids'], ['b', 'a'])
        self.assertEqual(pool.release('holder').request_id, 'b')
        self.assertEqual(pool.release('b').request_id, 'a')

    def test_set_max_concurrent_promotes_queued_work(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        pool.acquire('r0', priority=10)
        pool.acquire('r1', priority=1)
        pool.acquire('r2', priority=5)
        promoted = pool.set_max_concurrent(3)
        self.assertEqual([item.request_id for item in promoted], ['r2', 'r1'])
        self.assertEqual(pool.status()['active'], 3)
        self.assertEqual(pool.status()['queued'], 0)


class MaxConcurrentLocalConfigTests(unittest.TestCase):
    def test_default_and_persisted_configuration(self):
        with tempfile.TemporaryDirectory() as root:
            config = {'backends': {'local': {'mode': 'step', 'location': 'local', 'model': 'generated',
                                             'adapter': 'cointos_scheduler.control_socket', 'socket': '/generated'}}}
            first = service.application(root, config, 'http://generated')['service']
            self.assertEqual(inference_control.settings(first)['max_concurrent_local'], 4)

            inference_control.apply(first, {'max_concurrent_local': 2})
            second = service.application(root, config, 'http://generated')['service']
            self.assertEqual(inference_control.settings(second)['max_concurrent_local'], 2)
            self.assertNotIn('max_concurrent_local', second['config']['backends']['local'])

            for bad in (0, -1, True, 1.5, float('nan')):
                with self.assertRaises(ValueError):
                    inference_control.apply(second, {'max_concurrent_local': bad})


def _ok_chunk(text: str) -> bytes:
    payload = {
        'id': 'chatcmpl-test',
        'object': 'chat.completion.chunk',
        'model': 'fixture-local',
        'choices': [{'index': 0, 'delta': {'content': text}, 'finish_reason': 'stop'}],
    }
    return ('data: ' + json.dumps(payload) + '\n\ndata: [DONE]\n\n').encode()


class DispatchPoolAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def _start_service(self, *, max_concurrent_local: int = 2, snapshots: bool = False):
        # These tests submit inference directly. Real workers outlive runner.cleanup().
        self.enterContext(mock.patch.object(service, 'ensure_worker'))
        tmp = tempfile.TemporaryDirectory(prefix='local-admission-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        work = root / 'work'
        work.mkdir()
        config = {
            'poll_seconds': 0.002,
            'slice_seconds': 0.004,
            'max_concurrent_local': max_concurrent_local,
            'backends': {
                'local': {
                    'mode': 'step',
                    'location': 'local',
                    'adapter': 'cointos_scheduler.control_socket',
                    'url': 'http://127.0.0.1:1',
                    'namespace': 'testns',
                    'pool': 'local-gpu',
                    'model': 'fixture-local',
                    'context': 131072,
                    'output': 1024,
                    'snapshots': snapshots,
                }
            },
        }
        app = service.application(root / 'state', config, 'http://placeholder')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        app['service']['url'] = url
        http = ClientSession()
        self.addAsyncCleanup(http.close)
        return app['service'], url, work, http

    def _create_instance(self, svc, work: Path, ident: str, *, priority: float = 1):
        service.create(svc, {
            'id': ident,
            'backend': 'local',
            'priority': priority,
            'station': {'directory': str(work), 'tools': []},
        })
        return {'Authorization': 'Bearer ' + service.instance_token(svc, ident)}

    async def _wait_for(self, predicate, timeout: float = 2.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.001)
        self.fail('condition not satisfied before timeout')

    async def test_dispatch_pool_enforces_max_concurrent_local_cap_without_dropping(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=2)
        headers = {f'a{i}': self._create_instance(svc, work, f'a{i}', priority=1) for i in range(4)}

        in_flight: set[str] = set()
        peak_in_flight = 0
        hold = asyncio.Event()
        first_wave_seen: set[str] = set()

        async def fake_step(backend, owner, body, state, emit):
            nonlocal peak_in_flight
            in_flight.add(owner)
            peak_in_flight = max(peak_in_flight, len(in_flight))
            if state is None and not hold.is_set():
                first_wave_seen.add(owner)
                return {'state': {'prompt': [1, 2], 'generated': [], 'step': 1}, 'done': False, 'chunks': []}
            if not hold.is_set():
                await asyncio.sleep(0.001)
                return {'state': state, 'done': False, 'chunks': []}
            await emit(_ok_chunk(f'ok:{owner}'))
            in_flight.discard(owner)
            return {'state': state or {'prompt': [1], 'generated': [2]}, 'done': True, 'chunks': []}

        async def post(ident: str):
            async with http.post(
                url + '/v1/chat/completions',
                headers=headers[ident],
                json={'stream': True, 'messages': [{'role': 'user', 'content': ident}]},
            ) as resp:
                return resp.status, await resp.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(control_socket, 'release'):
            tasks = [asyncio.create_task(post(f'a{i}')) for i in range(4)]
            await self._wait_for(
                lambda: len(first_wave_seen) == 2
                and svc['admission_pools']['local-gpu'].status()['queued'] == 2
            )
            with service.store.transaction(svc['root']) as db:
                active = service.store.all_records(db, 'inference')
                self.assertTrue(active)
                self.assertTrue(all(row.get('native') is None for row in active))
            snap = inference_control.snapshot(svc)
            pool_status = snap['admission']['pools']['local-gpu']
            self.assertEqual(pool_status['max_concurrent'], 2)
            self.assertEqual(pool_status['active'], 2)
            self.assertEqual(pool_status['queued'], 2)
            self.assertEqual(peak_in_flight, 2)

            hold.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=3.0)

        self.assertEqual([status for status, _ in results], [200, 200, 200, 200])
        self.assertLessEqual(peak_in_flight, 2)
        self.assertEqual(svc['admission_pools']['local-gpu'].status()['active'], 0)
        self.assertEqual(svc['admission_pools']['local-gpu'].status()['queued'], 0)

    async def test_live_priority_recovery_preserves_idle_instances_native_turn(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=1)
        headers = self._create_instance(svc, work, 'waiting', priority=100)
        finish = asyncio.Event()
        state = {'prompt': [1, 2], 'generated': [3], 'prefill_tokens': 1}

        async def fake_step(backend, owner, body, previous, emit):
            await asyncio.sleep(.001)
            if finish.is_set():
                await emit(_ok_chunk('done'))
            return {'state': state, 'done': finish.is_set(), 'chunks': []}

        async def post():
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': 'fixture'}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step):
            task = asyncio.create_task(post())
            try:
                await self._wait_for(lambda: any(
                    job.get('native') is state for job in svc['pools'].get('local-gpu', {}).values()))
                ident, job = next(iter(svc['pools']['local-gpu'].items()))
                # Idle instance state does not abandon an active native request.
                service.configure(svc, 'waiting', {'priority': 1000})
                await self._wait_for(lambda: job['priority'] == 1000)
                self.assertIs(svc['pools']['local-gpu'][ident], job)
                self.assertIs(job['native'], state)
                self.assertFalse(job['future'].done())
                service.configure(svc, 'waiting', {'priority': 100})
                await self._wait_for(lambda: job['priority'] == 100)
                finish.set()
                self.assertEqual((await asyncio.wait_for(task, 2))[0], 200)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_paused_turn_keeps_native_resident_without_a_replacement(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=1)
        headers = self._create_instance(svc, work, 'waiting', priority=100)
        finish = asyncio.Event()
        state = {'prompt': [1, 2], 'generated': [3], 'prefill_tokens': 1}
        released = []

        async def fake_step(backend, owner, body, previous, emit):
            await asyncio.sleep(.001)
            if finish.is_set():
                await emit(_ok_chunk('done'))
            return {'state': state, 'done': finish.is_set(), 'chunks': []}

        async def post():
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': 'fixture'}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(control_socket, 'release', side_effect=lambda backend, owner: released.append(owner)):
            task = asyncio.create_task(post())
            try:
                await self._wait_for(lambda: any(
                    job.get('native') is state for job in svc['pools'].get('local-gpu', {}).values()))
                await service.control(svc, 'waiting', 'pause')
                await self._wait_for(lambda: svc['admission_pools']['local-gpu'].status()['active'] == 0)
                # No queued replacement claims the slot, so the warm resident stays.
                self.assertEqual(released, [])
                job = next(iter(svc['pools']['local-gpu'].values()))
                self.assertIs(job['native'], state)
                self.assertFalse(job['future'].done())
                finish.set()
                await service.control(svc, 'waiting', 'resume')
                self.assertEqual((await asyncio.wait_for(task, 2))[0], 200)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_dispatch_pool_preempts_lower_priority_spills_snapshot_and_restores(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=1, snapshots=True)
        low_headers = self._create_instance(svc, work, 'low', priority=1)
        high_headers = self._create_instance(svc, work, 'high', priority=50)

        low_started = asyncio.Event()
        release_high = asyncio.Event()
        high_started = asyncio.Event()
        step_order: list[str] = []
        released_residents: list[str] = []

        async def fake_step(backend, owner, body, state, emit):
            step_order.append(owner)
            if owner == 'low':
                if state is None:
                    low_started.set()
                    return {
                        'state': {'prompt': [1, 2], 'generated': [], 'step': 1},
                        'done': False,
                        'chunks': [],
                        'snapshot': b'kv-low-state',
                    }
                if not release_high.is_set():
                    await asyncio.sleep(0.005)
                    return {'state': state, 'done': False, 'chunks': []}
                await emit(_ok_chunk('low-done'))
                return {'state': state, 'done': True, 'chunks': []}
            high_started.set()
            await asyncio.wait_for(release_high.wait(), timeout=2.0)
            await emit(_ok_chunk('high-done'))
            return {'state': {'prompt': [3], 'generated': [4]}, 'done': True, 'chunks': []}

        async def post(headers, text):
            async with http.post(
                url + '/v1/chat/completions',
                headers=headers,
                json={'stream': True, 'messages': [{'role': 'user', 'content': text}]},
            ) as resp:
                return resp.status, await resp.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(control_socket, 'release', side_effect=lambda cfg, ident: released_residents.append(ident)):
            low_task = asyncio.create_task(post(low_headers, 'low-prompt'))
            await asyncio.wait_for(low_started.wait(), timeout=2.0)
            low_job_id = next(iter(svc['pools']['local-gpu']))

            high_task = asyncio.create_task(post(high_headers, 'high-prompt'))
            await asyncio.wait_for(high_started.wait(), timeout=2.0)

            pool = svc['admission_pools']['local-gpu']
            mgr = svc['snapshot_manager']
            key = pool.snapshot_key(low_job_id)
            self.assertEqual(released_residents, ['low'])
            self.assertEqual(mgr.locate(key)[0], 'disk')
            self.assertEqual(mgr.locate(key)[1].read_bytes(), b'kv-low-state')
            self.assertEqual(pool.status()['queued_ids'], [low_job_id])

            release_high.set()
            (st_low, _), (st_high, _) = await asyncio.wait_for(
                asyncio.gather(low_task, high_task), timeout=3.0
            )

        self.assertEqual(st_low, 200)
        self.assertEqual(st_high, 200)
        self.assertEqual(mgr.locate(key)[0], 'ram')
        self.assertEqual(step_order[0], 'low')
        self.assertEqual(step_order[-1], 'low')
        self.assertIn('high', step_order)

    async def test_dispatch_pool_serializes_same_session_compaction_and_generation(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=4)
        h1 = self._create_instance(svc, work, 'agent-1', priority=10)
        h2 = self._create_instance(svc, work, 'agent-2', priority=10)

        active_owners: set[str] = set()
        next_step = asyncio.Event()
        saw_self_overlap = False
        saw_peer_overlap = False
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        peer_started = asyncio.Event()

        async def fake_step(backend, owner, body, state, emit):
            nonlocal saw_self_overlap, saw_peer_overlap
            active_owners.add(owner)
            if 'agent-1' in active_owners and 'agent-1:client:compaction' in active_owners:
                saw_self_overlap = True
            if 'agent-2' in active_owners and 'agent-1:client:compaction' in active_owners:
                saw_peer_overlap = True
            if owner in ('agent-1', 'agent-1:client:compaction') and state is None and not release_first.is_set():
                first_started.set()
                return {'state': {'prompt': [1], 'generated': []}, 'done': False, 'chunks': []}
            if owner in ('agent-1', 'agent-1:client:compaction') and not release_first.is_set():
                next_step.set()
                await asyncio.sleep(0)
                return {'state': state, 'done': False, 'chunks': []}
            if owner == 'agent-2':
                peer_started.set()
            await emit(_ok_chunk(f'ok:{owner}'))
            active_owners.discard(owner)
            return {'state': state or {'prompt': [1], 'generated': [2]}, 'done': True, 'chunks': []}

        async def post(headers, text, compaction=False):
            payload = {'stream': True, 'messages': [{'role': 'user', 'content': text}]}
            if compaction:
                payload['runtime_purpose'] = 'compaction'
            async with http.post(url + '/v1/chat/completions', headers=headers, json=payload) as resp:
                return resp.status, await resp.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(control_socket, 'release'):
            # Phase 1: generation running first, compaction arrives concurrently -> must serialize.
            t_gen = asyncio.create_task(post(h1, 'gen-turn-1'))
            await asyncio.wait_for(first_started.wait(), timeout=2.0)
            t_cmp = asyncio.create_task(post(h1, 'cmp-turn-1', compaction=True))
            await self._wait_for(lambda: len(svc['pools']['local-gpu']) == 2)
            next_step.clear()
            await asyncio.wait_for(next_step.wait(), 2)
            self.assertEqual(svc['admission_pools']['local-gpu'].status()['active'], 1)
            release_first.set()
            results1 = await asyncio.wait_for(asyncio.gather(t_gen, t_cmp), timeout=3.0)
            self.assertEqual([st for st, _ in results1], [200, 200])

            # Phase 2: compaction running first, generation + peer arrive -> generation waits, peer runs.
            first_started.clear()
            release_first.clear()
            t_cmp2 = asyncio.create_task(post(h1, 'cmp-turn-2', compaction=True))
            await asyncio.wait_for(first_started.wait(), timeout=2.0)
            t_gen2 = asyncio.create_task(post(h1, 'gen-turn-2'))
            t_peer = asyncio.create_task(post(h2, 'peer-turn'))
            await asyncio.wait_for(peer_started.wait(), timeout=2.0)
            self.assertNotIn('agent-1', active_owners)
            release_first.set()
            results2 = await asyncio.wait_for(asyncio.gather(t_cmp2, t_gen2, t_peer), timeout=3.0)
            self.assertEqual([st for st, _ in results2], [200, 200, 200])

        self.assertFalse(saw_self_overlap)
        self.assertTrue(saw_peer_overlap)

    async def test_live_max_concurrent_local_increase_promotes_queued_job(self):
        svc, url, work, http = await self._start_service(max_concurrent_local=1)
        h0 = self._create_instance(svc, work, 'a0', priority=1)
        h1 = self._create_instance(svc, work, 'a1', priority=1)

        a0_started = asyncio.Event()
        a1_started = asyncio.Event()
        release = asyncio.Event()

        async def fake_step(backend, owner, body, state, emit):
            if owner == 'a0':
                a0_started.set()
                if not release.is_set():
                    await asyncio.sleep(0.005)
                    return {'state': {'prompt': [1], 'generated': []}, 'done': False, 'chunks': []}
            else:
                a1_started.set()
                if not release.is_set():
                    await asyncio.sleep(0.005)
                    return {'state': {'prompt': [1], 'generated': []}, 'done': False, 'chunks': []}
            await emit(_ok_chunk(owner))
            return {'state': state or {'prompt': [1], 'generated': [2]}, 'done': True, 'chunks': []}

        async def post(headers, text):
            async with http.post(
                url + '/v1/chat/completions',
                headers=headers,
                json={'stream': True, 'messages': [{'role': 'user', 'content': text}]},
            ) as resp:
                return resp.status, await resp.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(control_socket, 'release'):
            t0 = asyncio.create_task(post(h0, 'first'))
            await asyncio.wait_for(a0_started.wait(), timeout=2.0)
            t1 = asyncio.create_task(post(h1, 'second'))
            await self._wait_for(lambda: svc['admission_pools']['local-gpu'].status()['queued'] == 1)
            self.assertFalse(a1_started.is_set())

            inference_control.apply(svc, {'max_concurrent_local': 2})
            await asyncio.wait_for(a1_started.wait(), timeout=2.0)
            release.set()
            results = await asyncio.wait_for(asyncio.gather(t0, t1), timeout=3.0)

        self.assertEqual([st for st, _ in results], [200, 200])


if __name__ == '__main__':
    unittest.main()
