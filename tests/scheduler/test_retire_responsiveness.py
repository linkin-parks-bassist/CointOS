"""CPU-only tests for non-blocking step-backend retirement and race safety."""
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from aiohttp import ClientSession
from cointos_scheduler import control_socket, service, store
from tests.scheduler.test_runtime import start


class RetireResponsiveness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.state_root = self.directory / 'state'
        self.config = {
            'poll_seconds': 0.01,
            'backends': {
                'local': {
                    'mode': 'step',
                    'location': 'local',
                    'model': 'fixture',
                    'adapter': 'cointos_scheduler.control_socket',
                    'namespace': 'fixture',
                    'snapshots': True,
                }
            },
        }
        self.app = service.application(self.state_root, self.config, 'http://unused')
        self.runner, self.url = await start(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}

    async def call(self, path, body=None, headers=None):
        method = self.http.get if body is None else self.http.post
        kwargs = {'headers': headers or self.headers}
        if body is not None:
            kwargs['json'] = body
        async with method(self.url + path, **kwargs) as response:
            return response.status, await response.json()

    async def create_instance(self, ident='inst', **extra):
        payload = {
            'id': ident,
            'backend': 'local',
            'station': {'directory': str(self.directory), 'tools': [], 'local_only': True},
            **extra,
        }
        with patch.object(service, 'ensure_worker'):
            status, value = await self.call('/instances', payload)
        self.assertEqual(status, 200, value)
        return value

    async def wait_until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.001)
        self.fail('condition not satisfied before timeout')

    async def test_blocked_retire_does_not_block_stop_delete_complete_or_status(self):
        await self.create_instance('stop-me')
        await self.create_instance('delete-me')
        await self.create_instance('complete-me', lifetime='job', completion='explicit')

        entered = threading.Event()
        release = threading.Event()
        seen = []

        def blocked_retire(config, ident):
            seen.append((ident, config.get('timeout')))
            entered.set()
            release.wait(5)

        with patch.object(control_socket, 'retire', side_effect=blocked_retire):
            try:
                t0 = time.monotonic()
                s1, r1 = await self.call('/instances/stop-me/control', {'id': 'cmd-stop', 'action': 'stop'})
                s2, r2 = await self.call('/instances/delete-me/control', {'id': 'cmd-del', 'action': 'delete'})
                s3, r3 = await self.call('/instances/complete-me/control', {'id': 'cmd-done', 'action': 'complete', 'result': 'ok'})
                health, status = await asyncio.gather(self.call('/health'), self.call('/instances/stop-me/status'))
                self.assertLess(time.monotonic() - t0, 0.5)
                self.assertEqual((s1, s2, s3), (200, 200, 200))
                self.assertEqual(r1['status']['phase'], 'stopped')
                self.assertEqual(r2['status']['phase'], 'deleted')
                self.assertEqual(r3['status']['phase'], 'complete')
                self.assertEqual(health[0], 200)
                self.assertEqual(status[0], 200)
                await asyncio.to_thread(entered.wait, 2)
            finally:
                release.set()

            await self.wait_until(lambda: len(seen) == 3 and not self.app['service']['retire_tasks'])
            for _ident, timeout in seen:
                self.assertEqual(timeout, service.RETIRE_TIMEOUT_SECONDS)

        with contextlib.closing(store.connect(self.state_root)) as db:
            for ident in ('stop-me', 'delete-me', 'complete-me'):
                self.assertNotIn('retire_pending', store.require(db, 'instances', ident))

    async def test_resume_before_retire_acquires_lock_skips_stale_retire(self):
        await self.create_instance('resumed-early')
        svc = self.app['service']
        pool = service.pool_name(svc['config']['backends']['local'], 'local')
        lock = svc['backend_locks'].setdefault(pool, asyncio.Lock())

        with patch.object(control_socket, 'retire') as retire, patch.object(service, 'ensure_worker'):
            async with lock:
                status, _ = await self.call('/instances/resumed-early/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                await asyncio.sleep(0)
                retire.assert_not_called()
                status, resumed = await self.call('/instances/resumed-early/control', {'id': 'c-resume', 'action': 'resume'})
                self.assertEqual(status, 200)
                self.assertEqual(resumed['status']['instance']['generation'], 1)
            await asyncio.gather(*svc.get('retire_tasks', {}).values())
            retire.assert_not_called()

        with contextlib.closing(store.connect(self.state_root)) as db:
            current = store.require(db, 'instances', 'resumed-early')
            self.assertEqual(current['state'], 'idle')
            self.assertEqual(current['generation'], 1)
            self.assertNotIn('retire_pending', current)

    async def test_inflight_retire_holds_backend_lock_until_thread_exits_before_resumed_step(self):
        await self.create_instance('race-owner', driver='external', privacy={'diagnostics': False})
        order = []
        entered = threading.Event()
        release = threading.Event()

        def slow_retire(config, ident):
            order.append(('retire.start', ident, config['snapshots']))
            entered.set()
            release.wait(5)
            order.append(('retire.end', ident))

        async def fake_step(backend, owner, body, state, emit):
            order.append(('step', owner))
            await emit(json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}]}).encode())
            return {'state': {'done': True}, 'done': True, 'chunks': []}

        bound_headers = {'Authorization': 'Bearer ' + service.instance_token(self.app['service'], 'race-owner')}
        with patch.object(control_socket, 'retire', side_effect=slow_retire), patch.object(service.model, 'step', side_effect=fake_step):
            try:
                status, _ = await self.call('/instances/race-owner/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))

                # Resume succeeds while retire is still physically in-flight.
                status, resumed = await self.call('/instances/race-owner/control', {'id': 'c-resume', 'action': 'resume'})
                self.assertEqual(status, 200)
                self.assertEqual(resumed['status']['instance']['generation'], 1)

                # Start resumed inference; it MUST wait until retire physically exits.
                infer_task = asyncio.create_task(
                    self.call('/v1/chat/completions', {'messages': [{'role': 'user', 'content': 'hi'}]}, headers=bound_headers)
                )
                await self.wait_until(lambda: any(self.app['service']['pools'].values()))
                self.assertEqual(order, [('retire.start', 'race-owner', True)])
            finally:
                release.set()

            infer_status, _ = await asyncio.wait_for(infer_task, 2)
            self.assertEqual(infer_status, 200)

        self.assertEqual(order, [
            ('retire.start', 'race-owner', True),
            ('retire.end', 'race-owner'),
            ('step', 'race-owner'),
        ])

    async def test_retire_error_rereads_latest_metadata_and_preserves_privacy(self):
        self.app['service']['config']['retry_base_seconds'] = 0.5
        await self.create_instance('meta-priv', driver='external', privacy={'diagnostics': False})
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def failing_retire(config, ident):
            self.assertTrue(config['snapshots'])
            entered.set()
            release.wait(5)
            raise RuntimeError('SECRET-INTERNAL-DETAIL')

        with patch.object(control_socket, 'retire', side_effect=failing_retire):
            try:
                status, _ = await self.call('/instances/meta-priv/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                # Mutate metadata concurrently while retire is in-flight.
                status, _ = await self.call('/instances/meta-priv/configuration', {'compaction': False})
                self.assertEqual(status, 200)
                status, _ = await self.call('/instances/meta-priv/control', {'id': 'c-del', 'action': 'delete'})
                self.assertEqual(status, 200)
            finally:
                release.set()

            await self.wait_until(lambda: self._get_instance('meta-priv').get('cache_error') is not None)
            latest = self._get_instance('meta-priv')
            await self.http.close()
            await self.runner.cleanup()

        self.assertEqual(latest['state'], 'deleted')
        self.assertFalse(latest['compaction'])
        self.assertEqual(latest['cache_error'], 'RuntimeError')
        self.assertNotIn('SECRET-INTERNAL-DETAIL', latest['cache_error'])
        self.assertEqual(latest.get('retire_pending'), {'backend': 'local', 'generation': 0})

    async def test_controller_replacement_reconciles_pending_retire_with_privacy(self):
        await self.create_instance('reconcile-me', driver='external', privacy={'diagnostics': False})
        svc = self.app['service']
        pool = service.pool_name(svc['config']['backends']['local'], 'local')
        lock = svc['backend_locks'].setdefault(pool, asyncio.Lock())

        with patch.object(control_socket, 'retire') as retire:
            async with lock:
                status, _ = await self.call('/instances/reconcile-me/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                await self.wait_until(lambda: bool(lock._waiters))
                retire.assert_not_called()
                # Replace controller while retire is still pending (never started).
                await self.http.close()
                await self.runner.cleanup()
            retire.assert_not_called()

        # Verify durable pending marker survived controller shutdown.
        self.assertIn('retire_pending', self._get_instance('reconcile-me'))

        # Start replacement controller on the same state root.
        calls = []
        def reconciled_retire(config, ident):
            calls.append((ident, config['snapshots'], config['timeout']))

        with patch.object(control_socket, 'retire', side_effect=reconciled_retire):
            app2 = service.application(self.state_root, self.config, 'http://unused')
            runner2, _ = await start(app2)
            self.addAsyncCleanup(runner2.cleanup)
            await self.wait_until(lambda: len(calls) == 1)
            await self.wait_until(lambda: 'retire_pending' not in self._get_instance('reconcile-me'))

        self.assertEqual(calls, [('reconcile-me', True, service.RETIRE_TIMEOUT_SECONDS)])

    async def test_unsupported_custom_step_adapter_is_not_scheduled_for_thread_retire(self):
        await self.create_instance('custom-adapter')
        self.app['service']['config']['backends']['local']['adapter']='unavailable_custom_adapter'
        with patch.object(service.model, 'adapter', side_effect=AssertionError('optional cleanup must not import custom adapters')):
            status, _ = await self.call('/instances/custom-adapter/control', {'id': 'c-stop', 'action': 'stop'})
            self.assertEqual(status, 200)
            await self.wait_until(lambda: 'custom-adapter' not in self.app['service']['retire_tasks'])
        self.assertNotIn('retire_pending', self._get_instance('custom-adapter'))

    async def test_cleanup_cancellation_settles_inflight_retire_before_releasing_lock(self):
        self.app['service']['config']['backends']['local']['timeout'] = 0.5
        await self.create_instance('cancel-settle')
        entered = threading.Event()
        release = threading.Event()
        exited = threading.Event()
        seen_timeout = []

        def slow_retire(config, ident):
            seen_timeout.append(config['timeout'])
            entered.set()
            release.wait(5)
            exited.set()

        svc = self.app['service']
        pool = service.pool_name(svc['config']['backends']['local'], 'local')
        self.addCleanup(release.set)
        with patch.object(control_socket, 'retire', side_effect=slow_retire):
            try:
                status, _ = await self.call('/instances/cancel-settle/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await self.http.close()
                cleanup_task = asyncio.create_task(self.runner.cleanup())
                await self.wait_until(lambda: svc['retire_tasks']['cancel-settle'].cancelling())
                # Cancellation must NOT release backend_lock or complete cleanup while thread is alive.
                self.assertFalse(cleanup_task.done())
                self.assertTrue(svc['backend_locks'][pool].locked())
            finally:
                release.set()
            await asyncio.wait_for(cleanup_task, 2)
            self.assertTrue(exited.is_set())
            self.assertFalse(svc['backend_locks'][pool].locked())
        self.assertEqual(seen_timeout, [0.5])


    async def test_retire_failure_retains_pending_and_retries_with_paced_backoff(self):
        svc = self.app['service']
        svc['config']['retry_base_seconds'] = 0.01
        svc['config']['retry_max_seconds'] = 0.08
        await self.create_instance('retry-me')
        pool = service.pool_name(svc['config']['backends']['local'], 'local')
        attempts = []

        def flaky_retire(config, ident):
            attempts.append(time.monotonic())
            if len(attempts) < 3:
                raise RuntimeError(f'transient-{len(attempts)}')

        with patch.object(control_socket, 'retire', side_effect=flaky_retire):
            status, _ = await self.call('/instances/retry-me/control', {'id': 'c-stop', 'action': 'stop'})
            self.assertEqual(status, 200)
            await self.wait_until(lambda: len(attempts) == 1)
            await self.wait_until(lambda: self._get_instance('retry-me').get('cache_error') == 'transient-1')
            during_backoff = self._get_instance('retry-me')
            self.assertEqual(during_backoff.get('retire_pending'), {'backend': 'local', 'generation': 0})
            # Backend lock must NOT be held while waiting for the next retry.
            lock = svc['backend_locks'][pool]
            self.assertFalse(lock.locked())
            async with lock:
                pass
            await self.wait_until(lambda: len(attempts) == 3, timeout=3.0)
            await self.wait_until(lambda: 'retire_pending' not in self._get_instance('retry-me'))

        self.assertGreaterEqual(attempts[1] - attempts[0], 0.01)
        self.assertGreaterEqual(attempts[2] - attempts[1], 0.02)
        latest = self._get_instance('retry-me')
        self.assertNotIn('retire_pending', latest)
        self.assertNotIn('cache_error', latest)
        self.assertNotIn('retry-me', svc['retire_backoff'])

    async def test_retire_error_after_resume_does_not_contaminate_or_retry(self):
        svc = self.app['service']
        await self.create_instance('resumed-err', driver='external')
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def failing_retire(config, ident):
            calls.append(ident)
            entered.set()
            release.wait(5)
            raise RuntimeError('stale-resume-error')

        with patch.object(control_socket, 'retire', side_effect=failing_retire):
            try:
                status, _ = await self.call('/instances/resumed-err/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                status, resumed = await self.call('/instances/resumed-err/control', {'id': 'c-resume', 'action': 'resume'})
                self.assertEqual(status, 200)
                self.assertEqual(resumed['status']['instance']['generation'], 1)
            finally:
                release.set()

            await self.wait_until(lambda: 'resumed-err' not in svc['retire_tasks'])

        self.assertEqual(calls, ['resumed-err'])
        latest = self._get_instance('resumed-err')
        self.assertEqual(latest['state'], 'idle')
        self.assertEqual(latest['generation'], 1)
        self.assertNotIn('cache_error', latest)
        self.assertNotIn('retire_pending', latest)
        self.assertNotIn('resumed-err', svc['retire_backoff'])

    async def test_retire_error_after_rebind_does_not_contaminate_or_retry(self):
        svc = self.app['service']
        svc['config']['backends']['local2'] = {**svc['config']['backends']['local'], 'namespace': 'fixture-2'}
        await self.create_instance('rebound-err', driver='external')
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def failing_retire(config, ident):
            calls.append((ident, config.get('namespace')))
            entered.set()
            release.wait(5)
            raise RuntimeError('stale-rebind-error')

        with patch.object(control_socket, 'retire', side_effect=failing_retire):
            try:
                status, _ = await self.call('/instances/rebound-err/control', {'id': 'c-stop', 'action': 'stop'})
                self.assertEqual(status, 200)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                rebound = service.rebind(svc, 'rebound-err', {'id': 'rb-1', 'backend': 'local2'})
                self.assertEqual(rebound['backend'], 'local2')
                self.assertEqual(rebound['generation'], 1)
            finally:
                release.set()

            await self.wait_until(lambda: 'rebound-err' not in svc['retire_tasks'])

        self.assertEqual(calls, [('rebound-err', 'fixture')])
        latest = self._get_instance('rebound-err')
        self.assertEqual(latest['backend'], 'local2')
        self.assertEqual(latest['generation'], 1)
        self.assertNotIn('cache_error', latest)
        self.assertNotIn('retire_pending', latest)
        self.assertNotIn('rebound-err', svc['retire_backoff'])

    async def test_retire_retry_stops_when_instance_resumed_during_backoff(self):
        svc = self.app['service']
        svc['config']['retry_base_seconds'] = 0.02
        await self.create_instance('cancel-retry', driver='external')
        calls = []

        def failing_retire(config, ident):
            calls.append(ident)
            raise RuntimeError('transient-before-resume')

        with patch.object(control_socket, 'retire', side_effect=failing_retire):
            status, _ = await self.call('/instances/cancel-retry/control', {'id': 'c-stop', 'action': 'stop'})
            self.assertEqual(status, 200)
            await self.wait_until(lambda: len(calls) == 1 and 'cancel-retry' in svc['retire_backoff'])
            status, resumed = await self.call('/instances/cancel-retry/control', {'id': 'c-resume', 'action': 'resume'})
            self.assertEqual(status, 200)
            self.assertEqual(resumed['status']['instance']['generation'], 1)
            # Replay the old timer after resume; it must find no work.
            service._schedule_retire(svc, 'cancel-retry', {'backend': 'local', 'generation': 0})
            await self.wait_until(lambda: 'cancel-retry' not in svc['retire_tasks'])

        self.assertEqual(calls, ['cancel-retry'])
        latest = self._get_instance('cancel-retry')
        self.assertEqual(latest['state'], 'idle')
        self.assertEqual(latest['generation'], 1)
        self.assertNotIn('retire_pending', latest)
        self.assertNotIn('cancel-retry', svc['retire_backoff'])

    def _get_instance(self, ident):
        with contextlib.closing(store.connect(self.state_root)) as db:
            return store.require(db, 'instances', ident)


def test_terminal_ephemera_release_without_saving_resumable_state():
    backend = dict(mode='step', adapter='cointos_scheduler.control_socket',
                   namespace='test', snapshots=True, save_terminal_ephemera=False)
    svc = {'config': {'backends': {'local': backend}}}
    for state in ('complete', 'deleted'):
        cfg = service._retire_backend_config(svc, dict(lifetime='job', state=state), 'local')
        with patch.object(control_socket, 'call', return_value={
                'owners': ['test:x', 'test:x:client:1', 'test:y']}) as call:
            control_socket.retire(cfg, 'x')
        assert [c.args[1] for c in call.call_args_list] == ['residents', 'release_residents']
        assert call.call_args.kwargs['owners'] == ['test:x', 'test:x:client:1']
    for lifetime, state in [('job', 'stopped'), ('persistent', 'complete'), ('persistent', 'deleted')]:
        cfg = service._retire_backend_config(svc, dict(lifetime=lifetime, state=state), 'local')
        assert cfg['snapshots']
