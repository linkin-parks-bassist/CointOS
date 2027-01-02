"""Fast tests for local-agent pool admission, priority/age and critical events."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import ClientSession

from cointos_scheduler import local_agents, service, store
from tests.scheduler.test_runtime import start


def _make_service(root: Path, **config):
    backends = config.pop('backends', {
        'local': {'location': 'local', 'mode': 'step', 'model': 'fixture'},
    })
    cfg = {
        'slice_seconds': 1.0,
        'max_concurrent_local': 1,
        'max_local_agents': 2,
        'max_local_exempt_agents': 2,
        'local_agent_preempt_ratio': 2.0,
        'local_agent_aging_seconds': 60.0,
        'local_agent_min_active_seconds': 0.0,
        'local_agent_overload_cap': 1,
        'local_agent_overload_window_seconds': 45.0,
        'local_agent_overload_prefill_ratio': 0.6,
        'local_agent_overload_hold_seconds': 0.0,
        'backends': backends,
        **config,
    }
    return {
        'root': root, 'config': cfg, 'url': 'http://generated',
        'pools': {}, 'admission_pools': {}, 'local_agents_samples': [],
        'local_agents_status': {}, 'closing': False,
    }


def _instance(ident: str, *, priority: float = 1, exempt: bool = False,
              state: str = 'idle', lifetime: str = 'job', **extra):
    return {
        'id': ident, 'backend': 'local', 'backend_location': 'local',
        'state': state, 'lifetime': lifetime, 'priority': priority,
        'local_agent_exempt': exempt, 'station': {'directory': '/tmp', 'tools': []},
        **extra,
    }


def _request(ident: str, *, state: str = 'queued', event_priority: str | None = None,
             created_at: float = 100.0):
    payload = {
        'id': 'req-' + ident, 'instance': ident, 'state': state,
        'created_at': created_at, 'text': 'fixture', 'mode': 'queue',
    }
    if event_priority is not None:
        payload['event_priority'] = event_priority
    return payload


def _put(root: Path, instance: dict, request: dict | None = None):
    with store.transaction(root) as db:
        store.put(db, 'instances', instance['id'], instance)
        if request is not None:
            store.put(db, 'requests', request['id'], request)


def _read(root: Path, ident: str) -> dict:
    with store.transaction(root) as db:
        return store.require(db, 'instances', ident)


class LocalAgentAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = store.initialize(Path(self.tmp.name))
        self.worker_patch = mock.patch.object(service, 'ensure_worker')
        self.ensure_worker = self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)

    def test_general_pool_caps_active_agents_and_promotes_by_priority_then_age(self):
        svc = _make_service(self.root)
        for ident, priority, created in (
            ('a-high', 10, 100.0),
            ('a-low-old', 1, 101.0),
            ('a-mid', 5, 102.0),
            ('a-low-new', 1, 103.0),
        ):
            _put(self.root, _instance(ident, priority=priority), _request(ident, created_at=created))
        status = service.reconcile_local_agents(svc, now=110.0)
        self.assertEqual(status['active'], 2)
        self.assertEqual(status['benched'], 2)
        self.assertEqual(set(status['active_ids']), {'a-high', 'a-mid'})
        self.assertEqual(_read(self.root, 'a-low-old')['local_admission'], 'benched')

        # Completing the mid agent frees one seat; the older low-priority waiter wins.
        with store.transaction(self.root) as db:
            request = store.require(db, 'requests', 'req-a-mid')
            request['state'] = 'complete'
            store.put(db, 'requests', request['id'], request)
            instance = store.require(db, 'instances', 'a-mid')
            instance.pop('active_request', None)
            store.put(db, 'instances', 'a-mid', instance)
        status = service.reconcile_local_agents(svc, now=120.0)
        self.assertIn('a-low-old', status['active_ids'])
        self.assertIn('a-low-new', status['benched_ids'])

        # Even with priority advantage, a long-waiting agent eventually ages ahead
        # of a newer candidate when a seat frees.
        svc['config']['local_agent_aging_seconds'] = 10.0
        status = service.reconcile_local_agents(svc, now=600.0)
        self.assertEqual(status['active'], 2)

    def test_preemption_needs_ratio_dwell_and_tier_upgrade_bypasses_dwell(self):
        svc = _make_service(self.root, max_local_agents=1,
                            local_agent_min_active_seconds=5.0)
        _put(self.root, _instance('holder', priority=10), _request('holder'))
        status = service.reconcile_local_agents(svc, now=100.0)
        self.assertEqual(status['active_ids'], ['holder'])

        _put(self.root, _instance('small', priority=15), _request('small'))
        status = service.reconcile_local_agents(svc, now=101.0)
        self.assertEqual(status['active_ids'], ['holder'])
        self.assertEqual(status['benched_ids'], ['small'])

        _put(self.root, _instance('big', priority=20, lifetime='persistent'),
             _request('big'))
        # Priority ratio is met (20 >= 2 * 10), but holder is still inside its dwell.
        status = service.reconcile_local_agents(svc, now=102.0)
        self.assertEqual(status['active_ids'], ['holder'])
        status = service.reconcile_local_agents(svc, now=106.0)
        self.assertEqual(status['active_ids'], ['big'])
        self.assertIn('holder', status['benched_ids'])

        # A higher standing priority displaces after the dwell guard elapses.
        _put(self.root, _instance('coin', priority=1000, lifetime='persistent'),
             _request('coin'))
        status = service.reconcile_local_agents(svc, now=106.5)
        self.assertEqual(status['active_ids'], ['big'])
        status = service.reconcile_local_agents(svc, now=112.0)
        self.assertEqual(status['active_ids'], ['coin'])
        self.assertIn('big', status['benched_ids'])

        # Critical never preempts critical, even when standing priorities differ.
        with store.transaction(self.root) as db:
            for ident in ('big', 'coin'):
                request = store.require(db, 'requests', 'req-' + ident)
                request['event_priority'] = 'critical'
                store.put(db, 'requests', request['id'], request)
        status = service.reconcile_local_agents(svc, now=113.0)
        self.assertEqual(status['active_ids'], ['coin'])

    def test_critical_event_unbenches_waiting_agent_ahead_of_active_coin(self):
        svc = _make_service(self.root, max_local_agents=1,
                            local_agent_min_active_seconds=60.0)
        _put(self.root, _instance('coin', priority=1000, lifetime='persistent'),
             _request('coin'))
        _put(self.root, _instance('child', priority=2), _request('child'))
        status = service.reconcile_local_agents(svc, now=100.0)
        self.assertEqual(status['active_ids'], ['coin'])
        self.assertEqual(status['benched_ids'], ['child'])

        with store.transaction(self.root) as db:
            request = store.require(db, 'requests', 'req-child')
            request['event_priority'] = 'critical'
            store.put(db, 'requests', request['id'], request)
        status = service.reconcile_local_agents(svc, now=101.0)
        self.assertEqual(status['active_ids'], ['child'])
        self.assertIn('coin', status['benched_ids'])
        self.assertEqual(_read(self.root, 'child')['local_event_priority'], 'critical')
        self.assertEqual(_read(self.root, 'child')['local_admission'], 'active')

    def test_exempt_pool_does_not_consume_general_cap_and_adds_request_slots(self):
        svc = _make_service(self.root, max_local_agents=1,
                            max_local_exempt_agents=2, max_concurrent_local=1)
        _put(self.root, _instance('general', priority=1), _request('general'))
        _put(self.root, _instance('coin-a', priority=1, exempt=True), _request('coin-a'))
        _put(self.root, _instance('coin-b', priority=1, exempt=True), _request('coin-b'))
        _put(self.root, _instance('coin-c', priority=1, exempt=True), _request('coin-c'))
        status = service.reconcile_local_agents(svc, now=110.0)
        self.assertEqual(status['active'], 3)
        self.assertEqual(status['active_exempt'], 2)
        self.assertEqual(set(status['active_ids']), {'general', 'coin-a', 'coin-b'})
        self.assertEqual(status['benched_ids'], ['coin-c'])
        pool = service._admission_pool(svc, 'local-gpu')
        self.assertEqual(pool.max_concurrent, 1 + 2)
        # The general pool's exempt flag can be configured through the normal endpoint.
        with store.transaction(self.root) as db:
            inst = store.require(db, 'instances', 'general')
            store.put(db, 'instances', 'general', inst)
        service.configure(svc, 'general', {'local_agent_exempt': True})
        self.assertTrue(_read(self.root, 'general')['local_agent_exempt'])

    def test_overload_benches_lower_general_agents_but_keeps_critical_and_recovers(self):
        svc = _make_service(self.root, max_local_agents=3,
                            local_agent_overload_cap=1,
                            local_agent_overload_hold_seconds=0.0)
        for ident, priority in (('critical', 1), ('mid', 5), ('high', 9)):
            request = _request(ident, created_at=100.0)
            if ident == 'critical':
                request['event_priority'] = 'critical'
            _put(self.root, _instance(ident, priority=priority), request)
        # Trigger fresh prefill-grind samples within the window.
        svc['local_agents_samples'] = [
            {'at': 100.0 + i, 'owner': 'mid', 'seconds': 1.0,
             'prefill': 4096, 'generated': 0, 'cache_reset': False}
            for i in range(4)
        ]
        status = service.reconcile_local_agents(svc, now=105.0)
        self.assertTrue(status['overloaded'])
        self.assertEqual(status['overload_reason'], 'prefill')
        self.assertEqual(status['general_cap'], 1)
        # During overload, the critical agent occupies the single overload seat
        # rather than running 2+ huge local contexts concurrently.
        self.assertEqual(status['active'], 1)
        self.assertEqual(set(status['active_ids']), {'critical'})
        self.assertEqual(set(status['benched_ids']), {'high', 'mid'})

        # Clearing the samples and advancing beyond the hold window restores capacity.
        svc['local_agents_samples'] = []
        status = service.reconcile_local_agents(svc, now=106.0)
        self.assertFalse(status['overloaded'])
        self.assertEqual(status['general_cap'], 3)
        self.assertEqual(status['active'], 3)

    def test_overload_still_throttles_without_critical_and_does_not_oscillate_with_critical(self):
        svc = _make_service(self.root, max_local_agents=3,
                            local_agent_overload_cap=1,
                            local_agent_overload_hold_seconds=0.0)
        for ident, priority in (('mid', 2), ('high', 9)):
            _put(self.root, _instance(ident, priority=priority), _request(ident))
        samples = [
            {'at': 100.0 + i, 'owner': 'high', 'seconds': 1.0,
             'prefill': 4096, 'generated': 0, 'cache_reset': False}
            for i in range(4)
        ]
        svc['local_agents_samples'] = list(samples)
        status = service.reconcile_local_agents(svc, now=105.0)
        self.assertEqual(status['general_cap'], 1)
        self.assertEqual(status['active_ids'], ['high'])

        # A protected critical agent occupies the single overload seat and
        # benches non-critical agents until overload clears.
        _put(self.root, _instance('critical', priority=1),
             {**_request('critical'), 'event_priority': 'critical'})
        status = service.reconcile_local_agents(svc, now=105.5)
        self.assertTrue(status['overloaded'])
        self.assertEqual(status['general_cap'], 1)
        self.assertEqual(set(status['active_ids']), {'critical'})
        self.assertEqual(set(status['benched_ids']), {'high', 'mid'})
        # Sustained overload with critical active does not flap seats.
        svc['local_agents_samples'] = list(samples) + [
            {'at': 105.6, 'owner': 'critical', 'seconds': 1.0,
             'prefill': 4096, 'generated': 0, 'cache_reset': False}
        ]
        status = service.reconcile_local_agents(svc, now=106.0)
        self.assertEqual(set(status['active_ids']), {'critical'})

    def test_disabled_or_terminal_agents_release_seats(self):
        svc = _make_service(self.root, max_local_agents=1)
        _put(self.root, _instance('a'), _request('a'))
        _put(self.root, _instance('b'), _request('b'))
        status = service.reconcile_local_agents(svc, now=100.0)
        self.assertEqual(status['active_ids'], ['a'])
        with store.transaction(self.root) as db:
            inst = store.require(db, 'instances', 'a')
            inst['state'] = 'paused'
            store.put(db, 'instances', 'a', inst)
        status = service.reconcile_local_agents(svc, now=101.0)
        self.assertEqual(status['active_ids'], ['b'])
        self.assertNotIn('local_admission', _read(self.root, 'a'))


class DispatchPoolAgentAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_benched_agents_inference_waits_for_seat_promotion(self):
        tmp = tempfile.TemporaryDirectory(prefix='local-agents-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'state'
        work = Path(tmp.name) / 'work'
        work.mkdir()
        config = {
            'poll_seconds': 0.002,
            'slice_seconds': 0.004,
            'max_concurrent_local': 1,
            'max_local_agents': 1,
            'max_local_exempt_agents': 2,
            'local_agent_min_active_seconds': 0.0,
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
        app = service.application(root, config, 'http://placeholder')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        svc = app['service']
        svc['url'] = url
        http = ClientSession()
        self.addAsyncCleanup(http.close)

        def create(ident, priority):
            service.create(svc, {
                'id': ident, 'backend': 'local', 'priority': priority,
                'lifetime': 'persistent',
                'station': {'directory': str(work), 'tools': []},
            })
            return {'Authorization': 'Bearer ' + service.instance_token(svc, ident)}

        high_headers = create('high', priority=10)
        low_headers = create('low', priority=1)
        high_started = asyncio.Event()
        release_high = asyncio.Event()
        low_started = asyncio.Event()
        step_order = []

        async def fake_step(backend, owner, body, state, emit):
            step_order.append(owner)
            if owner == 'high':
                high_started.set()
                await asyncio.wait_for(release_high.wait(), timeout=2.0)
            else:
                low_started.set()
            return {'state': {'prompt': [1], 'generated': [2]},
                    'done': True, 'chunks': [], 'text': 'done'}

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service, 'ensure_worker'), \
             mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            high_task = asyncio.create_task(post(high_headers, 'high'))
            await asyncio.wait_for(high_started.wait(), timeout=2.0)
            low_task = asyncio.create_task(post(low_headers, 'low'))
            # Low's request exists in the pool but is benched behind high's seat.
            for _ in range(200):
                if any(job.get('owner') == 'low' for pool in svc['pools'].values() for job in pool.values()):
                    break
                await asyncio.sleep(0.002)
            await asyncio.sleep(0.02)
            self.assertFalse(low_started.is_set())
            self.assertEqual(step_order, ['high'])
            high_instance = _read(svc['root'], 'high')
            low_instance = _read(svc['root'], 'low')
            self.assertEqual(high_instance['local_admission'], 'active')
            self.assertEqual(low_instance['local_admission'], 'benched')

            release_high.set()
            high_status, _ = await asyncio.wait_for(high_task, timeout=2.0)
            low_status, _ = await asyncio.wait_for(low_task, timeout=3.0)
        self.assertEqual((high_status, low_status), (200, 200))
        self.assertEqual(step_order, ['high', 'low'])
        self.assertEqual(svc['admission_pools']['local-gpu'].status()['active'], 0)

    async def test_bounded_wait_reserves_slice_for_low_weight_agent_beside_critical_peer(self):
        tmp = tempfile.TemporaryDirectory(prefix='local-fairness-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'state'
        work = Path(tmp.name) / 'work'
        work.mkdir()
        config = {
            'poll_seconds': 0.002,
            'slice_seconds': 0.01,
            'max_wait_seconds': 0.05,
            'max_concurrent_local': 4,
            'max_local_agents': 2,
            'max_local_exempt_agents': 2,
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
        app = service.application(root, config, 'http://placeholder')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        svc = app['service']
        svc['url'] = url
        http = ClientSession()
        self.addAsyncCleanup(http.close)

        def create(ident, priority):
            service.create(svc, {
                'id': ident, 'backend': 'local', 'priority': priority,
                'lifetime': 'persistent',
                'station': {'directory': str(work), 'tools': []},
            })
            return {'Authorization': 'Bearer ' + service.instance_token(svc, ident)}

        critical_headers = create('critical', 1_000_000_000)
        normal_headers = create('normal', 2)
        critical_started = asyncio.Event()
        finish_critical = asyncio.Event()
        step_order = []
        normal_done_at = None

        async def fake_step(backend, owner, body, state, emit):
            nonlocal normal_done_at
            await asyncio.sleep(0)
            step_order.append(owner)
            generated = list((state or {}).get('generated') or [])
            generated.append(2)
            if owner == 'critical':
                critical_started.set()
                if finish_critical.is_set():
                    return {'state': {'prompt': [1], 'generated': generated},
                            'done': True, 'chunks': [], 'text': 'done'}
                return {'state': {'prompt': [1], 'generated': generated},
                        'done': False, 'chunks': []}
            normal_done_at = asyncio.get_running_loop().time()
            return {'state': {'prompt': [1], 'generated': generated},
                    'done': True, 'chunks': [], 'text': 'done'}

        async def post(headers, text):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': text}]}) as response:
                return response.status, await response.text()

        with mock.patch.object(service, 'ensure_worker'), \
             mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            critical_task = asyncio.create_task(post(critical_headers, 'critical'))
            await asyncio.wait_for(critical_started.wait(), timeout=2.0)
            await asyncio.sleep(0.03)
            normal_started_at = asyncio.get_running_loop().time()
            normal_task = asyncio.create_task(post(normal_headers, 'normal'))
            normal_status, _ = await asyncio.wait_for(normal_task, timeout=2.0)
            elapsed = normal_done_at - normal_started_at
            # Without the bounded wait, weight 1e9 wins essentially every
            # 0.01 s slice and the weight-2 job never reaches the backend.
            self.assertEqual(normal_status, 200)
            self.assertLess(elapsed, 1.0)
            self.assertIn('normal', step_order)
            finish_critical.set()
            critical_status, _ = await asyncio.wait_for(critical_task, timeout=2.0)
        self.assertEqual(critical_status, 200)
        self.assertGreater(step_order.count('critical'), 1)

    async def test_dispatch_records_decode_after_adapter_mutates_state_in_place(self):
        tmp = tempfile.TemporaryDirectory(prefix='local-progress-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'state'
        work = Path(tmp.name) / 'work'
        work.mkdir()
        config = {
            'poll_seconds': 0.002,
            'slice_seconds': 0.004,
            'max_concurrent_local': 1,
            'max_local_agents': 1,
            'max_local_exempt_agents': 1,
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
        app = service.application(root, config, 'http://placeholder')
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        svc = app['service']
        svc['url'] = url
        http = ClientSession()
        self.addAsyncCleanup(http.close)
        headers = {'Authorization': 'Bearer ' + service.instance_token(svc, 'agent')}
        service.create(svc, {
            'id': 'agent', 'backend': 'local', 'priority': 10,
            'lifetime': 'persistent',
            'station': {'directory': str(work), 'tools': []},
        })

        async def fake_step(backend, owner, body, state, emit):
            # The native adapter mutates the same state dict in place, like
            # control_socket.step does across prefill and decode steps.
            if state is None:
                state = {'prompt': [1], 'generated': [], 'prefill_tokens': 4096,
                         'prefill_position': 4096}
                return {'state': state, 'done': False, 'chunks': [],
                        'native_metrics': {'prefill_tokens': 4096}}
            state['generated'].extend([2] * 128)
            return {'state': state, 'done': True, 'chunks': [],
                    'native_metrics': {'tokens': [2] * 128}}

        with mock.patch.object(service, 'ensure_worker'), \
             mock.patch.object(service.model, 'step', side_effect=fake_step), \
             mock.patch.object(service.control_socket, 'release'):
            async with http.post(url + '/v1/chat/completions', headers=headers,
                                 json={'stream': True, 'messages': [{'role': 'user', 'content': 'go'}]}) as response:
                self.assertEqual(response.status, 200)
                await response.text()
        samples = svc['local_agents_samples']
        self.assertTrue(any(item.get('generated', 0) >= 128 for item in samples), samples)
        self.assertTrue(any(item.get('prefill', 0) >= 4096 for item in samples), samples)

    async def test_local_agents_loop_clears_wake_and_does_not_busy_spin(self):
        tmp = tempfile.TemporaryDirectory(prefix='local-agents-wake-')
        self.addCleanup(tmp.cleanup)
        root = store.initialize(Path(tmp.name) / 'state')
        svc = _make_service(root)
        svc['local_agents_wake'] = asyncio.Event()
        calls = 0
        first_done = asyncio.Event()
        second_done = asyncio.Event()
        original = service.reconcile_local_agents

        def counted(s, *args, **kwargs):
            nonlocal calls
            calls += 1
            result = original(s, *args, **kwargs)
            if calls == 1:
                first_done.set()
            elif calls == 2:
                second_done.set()
            return result

        with mock.patch.object(service, 'reconcile_local_agents', side_effect=counted):
            task = asyncio.create_task(service.local_agents_loop(svc))
            try:
                await asyncio.wait_for(first_done.wait(), timeout=2.0)
                # Trigger one wake; the loop must clear it and return to idle sleep.
                service._notify_local_agents(svc)
                await asyncio.wait_for(second_done.wait(), timeout=2.0)
                await asyncio.sleep(0.05)
                self.assertEqual(calls, 2)
                self.assertFalse(svc['local_agents_wake'].is_set())
            finally:
                svc['closing'] = True
                service._notify_local_agents(svc)
                service.lifecycle_push.close_watcher(svc)
                await asyncio.wait_for(task, timeout=2.0)

    def test_http_request_mode_prefill_seconds_triggers_overload_even_when_generated_nonzero(self):
        samples = []
        # Two HTTP /v1/chat/completions requests that spent 38s prefilling 60k tokens
        # and 1.5s decoding 130 tokens each (previously miscounted as 100% decode!).
        local_agents.record_step(
            samples, now=100.0, owner='agent_a', seconds=39.5,
            prefill=60000, generated=130, cache_reset=True,
            prefill_seconds=38.0, decode_seconds=1.5, window_seconds=60.0,
        )
        local_agents.record_step(
            samples, now=140.0, owner='agent_b', seconds=37.5,
            prefill=58000, generated=120, cache_reset=True,
            prefill_seconds=36.0, decode_seconds=1.5, window_seconds=60.0,
        )
        overloaded, detail = local_agents.prefill_grind(
            samples, now=141.0, window_seconds=60.0, prefill_ratio=0.65,
        )
        self.assertTrue(overloaded, detail)
        self.assertGreater(detail['prefill_share'], 0.90)
        self.assertEqual(detail['prefill_events'], 2)

        # Normal cached HTTP requests (0.4s prefill, 6.0s decode) must NOT trip overload.
        cached_samples = []
        for idx in range(3):
            local_agents.record_step(
                cached_samples, now=200.0 + idx * 10, owner='agent_a', seconds=6.4,
                prefill=300, generated=400, cache_reset=False,
                prefill_seconds=0.4, decode_seconds=6.0, window_seconds=60.0,
            )
        ok_over, ok_detail = local_agents.prefill_grind(
            cached_samples, now=230.0, window_seconds=60.0, prefill_ratio=0.65,
        )
        self.assertFalse(ok_over, ok_detail)

    def test_slow_prefill_ema_ignores_blips_latches_on_sustained_disaster_and_requires_explicit_reset(self):
        state = {}
        # A single 40s cold-start prefill blip must not trigger (below min_work_seconds=90s).
        tripped, snap = local_agents.update_slow_prefill_ema(state, now=100.0, prefill_seconds=40.0, decode_seconds=0.0)
        self.assertFalse(tripped)
        self.assertFalse(snap['latched'])
        # Sustained prefill hell (>= 60% prefill over real GPU work) triggers immediately and latches.
        tripped_any = False
        for step in range(1, 16):
            tripped, snap = local_agents.update_slow_prefill_ema(
                state, now=100.0 + step * 10.0, prefill_seconds=8.0, decode_seconds=2.0,
            )
            if tripped:
                tripped_any = True
        self.assertTrue(tripped_any)
        self.assertTrue(snap['latched'])
        self.assertGreaterEqual(snap['prefill_ratio'], 0.60)
        # Stays latched even after decode resumes until explicitly reset by the maintainer.
        tripped_again, snap2 = local_agents.update_slow_prefill_ema(
            state, now=400.0, prefill_seconds=0.0, decode_seconds=120.0,
        )
        self.assertFalse(tripped_again)
        self.assertTrue(snap2['latched'])
        # Explicit reset clears the latch and zeroes accumulators.
        cleared = local_agents.reset_slow_prefill_ema(state, now=401.0)
        self.assertFalse(cleared['latched'])
        self.assertEqual(cleared['prefill_s'], 0.0)
        self.assertEqual(cleared['decode_s'], 0.0)

    def test_reconcile_uses_partial_indexes_and_skips_noop_write_transaction(self):
        tmp = tempfile.TemporaryDirectory(prefix='local-agents-idx-')
        self.addCleanup(tmp.cleanup)
        root = store.initialize(Path(tmp.name))
        svc = _make_service(root)
        _put(root, _instance('coin', priority=100, lifetime='persistent'))
        # Seed historical completed requests that must not be scanned.
        with store.transaction(root) as db:
            for idx in range(5):
                store.put(db, 'requests', f'done-{idx}', {
                    'id': f'done-{idx}', 'instance': 'coin', 'state': 'complete',
                    'text': 'x' * 4096, 'created_at': 10.0 + idx,
                })
            plan_inst = [tuple(r) for r in db.execute(
                "EXPLAIN QUERY PLAN SELECT json_remove(body, '$.history') FROM records WHERE kind='instances' AND ("
                "  json_extract(body,'$.local_admission') IS NOT NULL"
                "  OR json_extract(body,'$.local_event_priority') IS NOT NULL"
                "  OR ("
                "    COALESCE(json_extract(body,'$.state'),'') NOT IN ('deleted','complete','failed','paused','stopped','exhausted')"
                "    AND COALESCE(json_extract(body,'$.exhausted'),0) != 1"
                "  )"
                ")"
            )]
            plan_req = [tuple(r) for r in db.execute(
                "EXPLAIN QUERY PLAN SELECT json_remove(body, '$.text', '$.context', '$.history') "
                "FROM records WHERE kind='requests' AND json_extract(body, '$.instance')=? "
                "AND json_extract(body, '$.state') IN ('queued','running','interrupted','failed') ORDER BY rowid",
                ('coin',),
            )]
        self.assertTrue(any('instances_local_admission' in str(row) for row in plan_inst), plan_inst)
        self.assertTrue(any('requests_admission' in str(row) for row in plan_req), plan_req)

        with mock.patch.object(store, 'transaction', wraps=store.transaction) as tx:
            status = service.reconcile_local_agents(svc, now=100.0)
            self.assertEqual(status['active'], 0)
            self.assertEqual(tx.call_count, 0)
            self.assertIsNone(service._local_agents_wait_timeout(svc, status))


if __name__ == '__main__':
    unittest.main()
