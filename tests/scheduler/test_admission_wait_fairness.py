"""Bounded-wait and fairness regressions for local admission and benched agents."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import ClientSession

from cointos_scheduler import admission, local_agents, service, snapshot_manager, store
from tests.scheduler.test_runtime import start


def _snapshot_manager(tmp: Path, budget: int = 4096) -> snapshot_manager.SnapshotManager:
    return snapshot_manager.SnapshotManager(tmp / 'ram', tmp / 'disk', budget_bytes=budget)


class AdmissionBoundedWaitTests(unittest.TestCase):
    def test_equal_tier_waiter_rotates_long_holder_and_protects_until_served(self):
        clock = [0.0]
        pool = admission.LocalAdmissionPool(1, max_wait_seconds=60.0, clock=lambda: clock[0])
        self.assertTrue(pool.acquire('holder', priority=1, idle=True, now=0.0).admitted)
        self.assertTrue(pool.acquire('waiter', priority=1, now=0.0).queued)
        self.assertEqual(pool.status()['active_ids'], ['holder'])

        clock[0] = 61.0
        promoted = pool.rebalance(now=61.0)
        self.assertEqual([(r.request_id, r.admitted, r.evicted) for r in promoted],
                         [('waiter', True, ('holder',))])
        self.assertEqual(pool.status()['active_ids'], ['waiter'])
        self.assertEqual(pool.status()['active'], 1)
        self.assertEqual(pool.status()['queued'], 0)

        # A higher-priority requeued holder cannot evict the overdue promotion
        # until it receives a dispatch step.
        requeued = pool.acquire('holder', priority=100, now=61.0)
        self.assertTrue(requeued.queued)
        self.assertEqual(pool.status()['active_ids'], ['waiter'])
        self.assertEqual(pool.rebalance(now=62.0), [])

        self.assertTrue(pool.mark_served('waiter'))
        promoted_again = pool.rebalance(now=62.0)
        self.assertEqual([(r.request_id, r.evicted) for r in promoted_again],
                         [('holder', ('waiter',))])
        self.assertEqual(pool.status()['active_ids'], ['holder'])

    def test_older_low_weight_waiter_is_bounded_across_repeated_higher_weight_arrivals(self):
        clock = [0.0]
        pool = admission.LocalAdmissionPool(1, max_wait_seconds=60.0, clock=lambda: clock[0])
        self.assertTrue(pool.acquire('active', priority=10, now=0.0).admitted)
        self.assertTrue(pool.acquire('old-low', priority=1, now=0.0).queued)
        selected = []
        active = 'active'
        for second in range(1, 61):
            clock[0] = float(second)
            self.assertTrue(pool.acquire(f'high-{second}', priority=10, now=float(second)).queued)
            result = pool.release(active, now=float(second))
            self.assertIsNotNone(result)
            active = result.request_id
            selected.append(active)
        self.assertTrue(all(name.startswith('high-') for name in selected[:59]), selected)
        self.assertEqual(selected[59], 'old-low')

    def test_suspension_preserves_queued_wait_across_benching_windows(self):
        clock = [0.0]
        pool = admission.LocalAdmissionPool(1, max_wait_seconds=60.0, clock=lambda: clock[0])
        self.assertTrue(pool.acquire('holder', priority=1, now=0.0).admitted)
        self.assertTrue(pool.acquire('waiter', priority=1, now=0.0).queued)
        self.assertFalse(pool.suspend('waiter'))
        clock[0] = 61.0
        self.assertTrue(pool.acquire('waiter', priority=1, now=61.0).queued)
        promoted = pool.rebalance(now=61.0)
        self.assertEqual([r.request_id for r in promoted], ['waiter'])
        self.assertEqual(promoted[0].evicted, ('holder',))

    def test_rotation_spills_snapshot_without_exceeding_memory_slot_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            clock = [0.0]
            pool = admission.LocalAdmissionPool(
                1, manager, max_wait_seconds=60.0, clock=lambda: clock[0])
            self.assertTrue(pool.acquire('holder', priority=1, idle=True,
                                         snapshot=b'kv-holder', now=0.0).admitted)
            self.assertTrue(pool.acquire('waiter', priority=1,
                                         snapshot=b'kv-waiter', now=0.0).queued)
            clock[0] = 61.0
            promoted = pool.rebalance(now=61.0)
            self.assertEqual(promoted[0].evicted, ('holder',))
            self.assertEqual(pool.status()['active'], 1)
            self.assertEqual(manager.locate(pool.snapshot_key('holder'))[0], 'disk')
            self.assertEqual(manager.locate(pool.snapshot_key('holder'))[1].read_bytes(), b'kv-holder')
            pool.release('waiter')
            restored = pool.acquire('holder', priority=1, now=61.0)
            self.assertTrue(restored.admitted)
            self.assertTrue(restored.restored)
            self.assertEqual(restored.snapshot, b'kv-holder')

    def test_release_of_failed_active_frees_slot_and_clears_wait_history(self):
        pool = admission.LocalAdmissionPool(1, max_wait_seconds=60.0)
        pool.acquire('failed', priority=2)
        pool.acquire('queued', priority=1)
        promoted = pool.release('failed')
        self.assertEqual(promoted.request_id, 'queued')
        self.assertEqual(pool.status()['active'], 1)
        self.assertEqual(pool.status()['queued'], 0)
        self.assertIsNone(pool.release('unknown'))
        self.assertEqual(pool.release('queued'), None)
        self.assertEqual(pool.status()['active'], 0)

    def test_invalid_max_wait_is_rejected(self):
        for bad in (0, -1, True, float('inf'), float('nan')):
            with self.assertRaises(ValueError):
                admission.LocalAdmissionPool(1, max_wait_seconds=bad)


class LocalAgentBoundedWaitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = store.initialize(Path(self.tmp.name))
        self.worker_patch = mock.patch.object(service, 'ensure_worker')
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)

    def _service(self, **config):
        cfg = {
            'slice_seconds': 1.0,
            'max_concurrent_local': 1,
            'max_local_agents': 1,
            'max_local_exempt_agents': 1,
            'local_agent_preempt_ratio': 2.0,
            'local_agent_aging_seconds': 60.0,
            'local_agent_min_active_seconds': 60.0,
            'local_agent_overload_cap': 1,
            'local_agent_overload_window_seconds': 45.0,
            'local_agent_overload_prefill_ratio': 0.6,
            'local_agent_overload_hold_seconds': 0.0,
            'max_wait_seconds': 60.0,
            'backends': {
                'local': {'location': 'local', 'mode': 'step', 'model': 'fixture'},
            },
            **config,
        }
        return {
            'root': self.root, 'config': cfg, 'url': 'http://generated',
            'pools': {}, 'admission_pools': {}, 'local_agents_samples': [],
            'local_agents_status': {}, 'closing': False,
        }

    def _put(self, ident, *, priority=1, event_priority=None, created_at=100.0):
        instance = {
            'id': ident, 'backend': 'local', 'backend_location': 'local',
            'state': 'idle', 'lifetime': 'persistent', 'priority': priority,
            'local_agent_exempt': False,
            'station': {'directory': '/tmp', 'tools': []},
        }
        request = {
            'id': 'req-' + ident, 'instance': ident, 'state': 'queued',
            'created_at': created_at, 'text': 'fixture', 'mode': 'queue',
        }
        if event_priority is not None:
            request['event_priority'] = event_priority
        with store.transaction(self.root) as db:
            store.put(db, 'instances', ident, instance)
            store.put(db, 'requests', request['id'], request)

    def _read(self, ident):
        with store.transaction(self.root) as db:
            return store.require(db, 'instances', ident)

    def test_overdue_benched_agent_preempts_critical_and_stays_protected_until_served(self):
        svc = self._service()
        self._put('critical', priority=1, event_priority='critical', created_at=100.0)
        self._put('normal', priority=2, created_at=100.0)
        status = service.reconcile_local_agents(svc, now=100.0)
        self.assertEqual(status['active_ids'], ['critical'])
        self.assertEqual(status['benched_ids'], ['normal'])

        # The overdue normal waiter displaces the active critical agent rather
        # than waiting forever behind its dominant tier.
        status = service.reconcile_local_agents(svc, now=161.0)
        self.assertEqual(status['active_ids'], ['normal'])
        self.assertIn('critical', status['benched_ids'])
        protected = self._read('normal')['local_admission_protected_until']
        self.assertGreater(protected, 161.0)

        # Critical tier cannot immediately preempt back while protection holds.
        status = service.reconcile_local_agents(svc, now=162.0)
        self.assertEqual(status['active_ids'], ['normal'])

        # A dispatch step observation clears protection; critical may then
        # return, and the normal waiter's next bound restarts when benched.
        svc['local_agent_served'] = {'normal': 162.5}
        status = service.reconcile_local_agents(svc, now=163.0)
        self.assertEqual(status['active_ids'], ['critical'])
        status = service.reconcile_local_agents(svc, now=222.0)
        self.assertEqual(status['active_ids'], ['critical'])
        status = service.reconcile_local_agents(svc, now=224.0)
        self.assertEqual(status['active_ids'], ['normal'])

    def test_oldest_overdue_waiter_fills_free_seat_before_higher_tier(self):
        svc = self._service(max_local_agents=1)
        self._put('holder', priority=1, created_at=100.0)
        self._put('old', priority=1, created_at=100.0)
        status = service.reconcile_local_agents(svc, now=120.0)
        self.assertEqual(status['active_ids'], ['holder'])
        self._put('new-high', priority=10, event_priority='critical', created_at=155.0)
        # Free the seat at a time when 'old' (waiting since 100) is overdue.
        with store.transaction(self.root) as db:
            request = store.require(db, 'requests', 'req-holder')
            request['state'] = 'complete'
            store.put(db, 'requests', request['id'], request)
        status = service.reconcile_local_agents(svc, now=161.0)
        self.assertEqual(status['active_ids'], ['old'])
        self.assertIn('new-high', status['benched_ids'])

    def test_wait_overdue_rejects_invalid_values(self):
        record = {'waiting_since': 10.0, 'id': 'a'}
        self.assertTrue(local_agents.wait_overdue(record, 70.0, 60.0))
        self.assertFalse(local_agents.wait_overdue(record, 69.9, 60.0))
        self.assertFalse(local_agents.wait_overdue(record, 70.0, 0))
        self.assertFalse(local_agents.wait_overdue({'waiting_since': None}, 70.0, 60.0))


def _local_config(**overrides):
    config = {
        'poll_seconds': 0.002,
        'slice_seconds': 0.01,
        'max_wait_seconds': 0.05,
        'max_concurrent_local': 4,
        'max_local_agents': 4,
        'max_local_exempt_agents': 4,
        'local_agent_min_active_seconds': 0.0,
        'local_agent_overload_hold_seconds': 0.0,
        'backends': {
            'local': {
                'mode': 'step', 'location': 'local',
                'adapter': 'cointos_scheduler.control_socket',
                'url': 'http://127.0.0.1:1', 'namespace': 'testns',
                'pool': 'local-gpu', 'model': 'fixture-local',
                'context': 1024, 'output': 128, 'snapshots': False,
            }
        },
    }
    config.update(overrides)
    return config


class BenchedOwnerKvRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_bench_keeps_in_flight_native_turn_resident_warm(self):
        tmp = tempfile.TemporaryDirectory(prefix='bench-resident-')
        self.addCleanup(tmp.cleanup)
        root = store.initialize(Path(tmp.name) / 'state')
        config = {
            'slice_seconds': 1.0,
            'max_concurrent_local': 1,
            'max_local_agents': 1,
            'max_local_exempt_agents': 1,
            'local_agent_min_active_seconds': 0.0,
            'local_agent_overload_hold_seconds': 0.0,
            'max_wait_seconds': 60.0,
            'backends': {
                'local': {
                    'mode': 'step', 'location': 'local',
                    'adapter': 'cointos_scheduler.control_socket',
                    'url': 'http://127.0.0.1:1', 'namespace': 'testns',
                    'pool': 'local-gpu', 'model': 'fixture-local',
                    'context': 131072, 'output': 128, 'snapshots': False,
                }
            },
        }
        svc = {
            'root': root, 'config': config, 'url': 'http://generated',
            'pools': {}, 'admission_pools': {}, 'local_agents_samples': [],
            'local_agents_status': {}, 'closing': False, 'backend_locks': {},
        }
        for ident, priority in (('holder', 1), ('finishing', 10)):
            instance = {
                'id': ident, 'backend': 'local', 'backend_location': 'local',
                'state': 'idle', 'lifetime': 'persistent', 'priority': priority,
                'local_agent_exempt': False,
                'station': {'directory': '/tmp', 'tools': []},
            }
            request = {
                'id': 'req-' + ident, 'instance': ident, 'state': 'queued',
                'created_at': 100.0, 'text': 'fixture', 'mode': 'queue',
            }
            with store.transaction(root) as db:
                store.put(db, 'instances', ident, instance)
                store.put(db, 'requests', request['id'], request)
        # An in-flight native turn owns a warm 42078-token resident and has
        # not yet finished prefilling; benching it must not release its KV.
        future = asyncio.get_running_loop().create_future()
        native = {
            'prompt': [7] * 42078,
            'generated': [],
            'prefill_position': 4096,
        }
        svc['pools']['local-gpu'] = {
            'job-holder': {
                'id': 'job-holder', 'owner': 'holder', 'client': 'holder',
                'backend': config['backends']['local'], 'paused': False,
                'native': native, 'future': future, 'body': {},
                'emit': lambda _chunk: None, 'yield_check': lambda: [],
                'priority': 1, 'purpose': 'generation', 'queued_at': 100.0,
            }
        }
        with mock.patch.object(service, 'ensure_worker'), \
             mock.patch.object(service.control_socket, 'release') as release:
            status = service.reconcile_local_agents(svc, now=100.0)
            await asyncio.sleep(0.02)
        self.assertEqual(status['active_ids'], ['finishing'])
        self.assertIn('holder', status['benched_ids'])
        release.assert_not_called()
        self.assertIs(svc['pools']['local-gpu']['job-holder']['native'], native)
        self.assertEqual(native['prefill_position'], 4096)
        future.cancel()


class DispatchBoundedWaitIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def _start(self, config, *, reconcile=True):
        tmp = tempfile.TemporaryDirectory(prefix='admission-fairness-')
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name) / 'work'
        work.mkdir()
        root = Path(tmp.name) / 'state'
        self.enterContext(mock.patch.object(service, 'ensure_worker'))
        if reconcile:
            self.enterContext(mock.patch.object(service, 'reconcile_local_agents', return_value={}))
        app = service.application(root, config, 'http://placeholder')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        svc = app['service']
        svc['url'] = url
        http = ClientSession()
        self.addAsyncCleanup(http.close)
        return svc, url, http, work

    def _create_active(self, svc, work, ident, priority):
        service.create(svc, {
            'id': ident, 'backend': 'local', 'priority': priority,
            'lifetime': 'persistent',
            'station': {'directory': str(work), 'tools': []},
        })
        with store.transaction(svc['root']) as db:
            instance = store.require(db, 'instances', ident)
            instance['local_admission'] = 'active'
            instance['local_admission_active_at'] = 1.0
            store.put(db, 'instances', ident, instance)
        return {'Authorization': 'Bearer ' + service.instance_token(svc, ident)}

    async def _wait_for(self, predicate, timeout=2.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.001)
        self.fail('condition not satisfied before timeout')

    async def test_benched_windows_do_not_reset_dispatch_wait_bound(self):
        svc, url, http, work = await self._start(_local_config(
            max_wait_seconds=0.03, slice_seconds=0.002,
            max_concurrent_local=4, max_local_agents=4))
        critical_headers = self._create_active(svc, work, 'critical', 1_000_000_000)
        normal_headers = self._create_active(svc, work, 'normal', 2)
        critical_started = asyncio.Event()
        normal_entered = asyncio.Event()
        allow_first_normal = asyncio.Event()
        normal_finished = asyncio.Event()
        normal_steps = 0
        finish = asyncio.Event()

        async def fake_step(backend, owner, body, state, emit):
            nonlocal normal_steps
            await asyncio.sleep(0)
            generated = list((state or {}).get('generated') or [])
            generated.append(1)
            if owner == 'critical':
                critical_started.set()
                if finish.is_set():
                    return {'state': {'prompt': [1], 'generated': generated},
                            'done': True, 'chunks': [], 'text': 'done'}
                return {'state': {'prompt': [1], 'generated': generated},
                        'done': False, 'chunks': []}
            normal_steps += 1
            if normal_steps == 1:
                normal_entered.set()
                await allow_first_normal.wait()
                # First step clears initial-prefill boost; later steps compete
                # purely by weight unless bounded wait makes normal overdue.
                return {'state': {'prompt': [1], 'generated': generated},
                        'done': False, 'chunks': []}
            normal_finished.set()
            return {'state': {'prompt': [1], 'generated': generated},
                    'done': True, 'chunks': [], 'text': 'done'}

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            critical_task = asyncio.create_task(post(critical_headers, 'critical'))
            await asyncio.wait_for(critical_started.wait(), timeout=2.0)
            normal_task = asyncio.create_task(post(normal_headers, 'normal'))
            await asyncio.wait_for(normal_entered.wait(), timeout=2.0)
            # Hold normal's first step, bench it, then release the step. From
            # here each active window is shorter than max_wait; only preserved
            # wait across benched windows can make it overdue.
            with store.transaction(svc['root']) as db:
                instance = store.require(db, 'instances', 'normal')
                instance['local_admission'] = 'benched'
                store.put(db, 'instances', 'normal', instance)
            allow_first_normal.set()
            await asyncio.sleep(0.002)
            for _ in range(3):
                if normal_finished.is_set():
                    break
                with store.transaction(svc['root']) as db:
                    instance = store.require(db, 'instances', 'normal')
                    instance['local_admission'] = 'active'
                    store.put(db, 'instances', 'normal', instance)
                await asyncio.sleep(0.008)
                with store.transaction(svc['root']) as db:
                    instance = store.require(db, 'instances', 'normal')
                    instance['local_admission'] = 'benched'
                    store.put(db, 'instances', 'normal', instance)
                await asyncio.sleep(0.008)
            normal_status, _ = await asyncio.wait_for(normal_task, timeout=1.5)
            finish.set()
            critical_status, _ = await asyncio.wait_for(critical_task, timeout=2.0)
        self.assertEqual((normal_status, critical_status), (200, 200))
        self.assertTrue(normal_finished.is_set())

    async def test_equal_priority_waiter_rotates_long_admission_holder_with_cap(self):
        svc, url, http, work = await self._start(_local_config(
            max_wait_seconds=0.02, slice_seconds=0.002,
            max_concurrent_local=1, max_local_agents=2))
        holder_headers = self._create_active(svc, work, 'holder', 1)
        waiter_headers = self._create_active(svc, work, 'waiter', 1)
        holder_started = asyncio.Event()
        waiter_started = asyncio.Event()
        allow_holder_done = asyncio.Event()
        active_steps = set()
        peak_active = 0

        async def fake_step(backend, owner, body, state, emit):
            nonlocal peak_active
            active_steps.add(owner)
            peak_active = max(peak_active, len(active_steps))
            try:
                await asyncio.sleep(0)
                generated = list((state or {}).get('generated') or [])
                generated.append(1)
                if owner == 'holder':
                    holder_started.set()
                    if not allow_holder_done.is_set():
                        return {'state': {'prompt': [1], 'generated': generated},
                                'done': False, 'chunks': []}
                else:
                    waiter_started.set()
                return {'state': {'prompt': [1], 'generated': generated},
                        'done': True, 'chunks': [], 'text': 'done'}
            finally:
                active_steps.discard(owner)

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            holder_task = asyncio.create_task(post(holder_headers, 'holder'))
            await asyncio.wait_for(holder_started.wait(), timeout=2.0)
            waiter_task = asyncio.create_task(post(waiter_headers, 'waiter'))
            await self._wait_for(
                lambda: svc['admission_pools']['local-gpu'].status()['queued'] == 1)
            # The holder keeps running; bounded wait must rotate the equal-tier
            # waiter into the single slot without exceeding the cap.
            await asyncio.wait_for(waiter_started.wait(), timeout=1.5)
            allow_holder_done.set()
            holder_status, _ = await asyncio.wait_for(holder_task, timeout=2.0)
            waiter_status, _ = await asyncio.wait_for(waiter_task, timeout=2.0)
        self.assertEqual((holder_status, waiter_status), (200, 200))
        self.assertLessEqual(peak_active, 1)
        status = svc['admission_pools']['local-gpu'].status()
        self.assertEqual((status['active'], status['queued']), (0, 0))

    async def test_bounded_wait_rotation_preserves_warm_native_prefix(self):
        svc, url, http, work = await self._start(_local_config(
            max_wait_seconds=0.015, slice_seconds=0.002,
            max_concurrent_local=1, max_local_agents=1), reconcile=False)
        a_headers = self._create_active(svc, work, 'a', 1)
        b_headers = self._create_active(svc, work, 'b', 1)
        warm = {}
        lost = []
        releases = []
        steps = {'a': 0, 'b': 0}

        def fake_release(config, ident):
            releases.append(ident)
            warm.pop(ident, None)

        async def fake_step(backend, owner, body, state, emit):
            await asyncio.sleep(0.003)
            if state is None:
                state = {'prompt': [1, 2, 3], 'generated': [], 'prefill_position': 1}
                warm[owner] = state
            elif owner not in warm:
                # Simulates Halogen releasing the owner between continuation
                # steps: the retained prefix is gone on resume.
                lost.append(owner)
            else:
                self.assertIs(state, warm[owner])
            steps[owner] += 1
            state['generated'].append(9)
            done = steps[owner] >= 4
            return {'state': state, 'done': done, 'chunks': [],
                    **({'text': 'done'} if done else {})}

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release', side_effect=fake_release):
            a_task = asyncio.create_task(post(a_headers, 'a'))
            b_task = asyncio.create_task(post(b_headers, 'b'))
            a_status, _ = await asyncio.wait_for(a_task, timeout=4.0)
            b_status, _ = await asyncio.wait_for(b_task, timeout=4.0)
        self.assertEqual((a_status, b_status), (200, 200))
        self.assertEqual(steps, {'a': 4, 'b': 4})
        self.assertEqual(lost, [])
        self.assertEqual(releases, [])

    async def test_failed_step_releases_slot_and_promotes_queued_waiter(self):
        svc, url, http, work = await self._start(_local_config(
            max_wait_seconds=10.0, slice_seconds=0.005,
            max_concurrent_local=1, max_local_agents=2))
        failing_headers = self._create_active(svc, work, 'failing', 1)
        waiter_headers = self._create_active(svc, work, 'waiter', 1)
        failing_started = asyncio.Event()
        waiter_started = asyncio.Event()

        async def fake_step(backend, owner, body, state, emit):
            if owner == 'failing':
                failing_started.set()
                await asyncio.sleep(0)
                raise RuntimeError('fixture step failure')
            waiter_started.set()
            return {'state': {'prompt': [1], 'generated': [2]},
                    'done': True, 'chunks': [], 'text': 'done'}

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            failing_task = asyncio.create_task(post(failing_headers, 'failing'))
            await asyncio.wait_for(failing_started.wait(), timeout=2.0)
            waiter_task = asyncio.create_task(post(waiter_headers, 'waiter'))
            waiter_status, _ = await asyncio.wait_for(waiter_task, timeout=2.0)
            failing_result = await asyncio.wait_for(failing_task, timeout=2.0)
        self.assertTrue(waiter_started.is_set())
        self.assertEqual(waiter_status, 200)
        self.assertNotEqual(failing_result[0], 200)
        status = svc['admission_pools']['local-gpu'].status()
        self.assertEqual((status['active'], status['queued']), (0, 0))


if __name__ == '__main__':
    unittest.main()
