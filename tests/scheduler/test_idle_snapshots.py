"""Idle cache commands share the scheduler's native lock and execution fence."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from cointos_scheduler import cache_snapshots, lifecycle_push, native_events, service, store


class IdleSnapshots(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = store.initialize(Path(directory.name))
        self.backend = {'mode': 'step', 'location': 'local', 'pool': 'native',
                        'adapter': 'cointos_scheduler.control_socket', 'snapshots': True, 'namespace': 'test'}
        self.service = {'root': self.root, 'config': {'backends': {'local': self.backend}},
                        'backend_locks': {}, 'closing': False}
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'agent', {'id': 'agent', 'state': 'idle', 'generation': 1,
                                               'session': 'session', 'backend': 'local'})
            self.command(db)

    def command(self, db, boundary=1):
        cache_snapshots.request(db, store.require_instance_metadata(db, 'agent'), boundary)

    def receipt(self):
        with contextlib.closing(store.connect(self.root)) as db:
            return store.get(db, 'idle_snapshots', 'agent')


    async def test_capture_waits_for_pool_drain(self):
        self.backend['defer_idle_saves'] = True
        self.service.update(pools={'native': {'busy': {}}}, maintain_wake=asyncio.Event())
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=[]) as capture:
            cache_snapshots.schedule_pending(self.service)
            self.assertFalse(self.service['idle_snapshot_tasks'])
            await cache_snapshots.capture(self.service, 'agent')
            self.assertEqual(self.receipt()['status'], 'pending')
            capture.assert_not_called()
            service._dequeue_job(self.service, 'native', 'busy')
            self.assertTrue(self.service['maintain_wake'].is_set())
            cache_snapshots.schedule_pending(self.service)
            await self.service['idle_snapshot_tasks']['agent']
            capture.assert_called_once()
            self.assertEqual(self.receipt()['status'], 'ready')

    async def test_idle_capture_is_durable_and_preserves_pause(self):
        with store.transaction(self.root) as db:
            instance = store.require(db, 'instances', 'agent')
            instance['state'] = 'paused'
            store.put(db, 'instances', 'agent', instance)
        result = [{'owner': 'test:agent', 'name': 'opaque', 'tokens': 100, 'bytes': 200}]
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=result) as capture:
            await cache_snapshots.capture(self.service, 'agent')
            await cache_snapshots.capture(self.service, 'agent')
        capture.assert_called_once()
        self.assertEqual(self.receipt()['captures'], result)
        self.assertEqual(self.receipt()['status'], 'ready')
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(store.require(db, 'instances', 'agent')['state'], 'paused')

    async def test_admission_before_native_lock_skips_stale_idle_command(self):
        lock = self.service['backend_locks'].setdefault('native', asyncio.Lock())
        with patch.object(cache_snapshots.control_socket, 'capture_residents') as capture:
            async with lock:
                task = asyncio.create_task(cache_snapshots.capture(self.service, 'agent'))
                await asyncio.sleep(0)
                with store.transaction(self.root) as db:
                    instance = store.require(db, 'instances', 'agent')
                    instance['active_request'] = 'incoming'
                    store.put(db, 'instances', 'agent', instance)
            await task
        capture.assert_not_called()
        self.assertEqual(self.receipt()['status'], 'pending')

    async def test_controller_cancellation_settles_capture_before_unlock(self):
        entered, finish = threading.Event(), threading.Event()
        def capture(*args):
            entered.set()
            finish.wait(3)
            return []
        with patch.object(cache_snapshots.control_socket, 'capture_residents', side_effect=capture):
            task = asyncio.create_task(cache_snapshots.capture(self.service, 'agent'))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(self.service['backend_locks']['native'].locked())
            finally:
                finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(self.receipt()['status'], 'pending')

    async def test_replacement_replays_pending_capture_without_lifecycle_change(self):
        replacement = {**self.service, 'backend_locks': {}}
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=[]):
            await cache_snapshots.capture(replacement, 'agent')
        self.assertEqual(self.receipt()['status'], 'ready')

    async def test_superseding_idle_boundary_wakes_after_capture_settles(self):
        self.service['maintain_wake'] = asyncio.Event()
        def capture(*args):
            with store.transaction(self.root) as db:
                self.command(db, boundary=2)
            return []
        with patch.object(cache_snapshots.control_socket, 'capture_residents', side_effect=capture):
            cache_snapshots.schedule_pending(self.service)
            await self.service['idle_snapshot_tasks']['agent']
            await asyncio.wait_for(self.service['maintain_wake'].wait(), 1)
        self.assertEqual(self.receipt()['boundary'], 2)
        self.assertEqual(self.receipt()['status'], 'pending')
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=[]):
            cache_snapshots.schedule_pending(self.service)
            await self.service['idle_snapshot_tasks']['agent']
        self.assertEqual(self.receipt()['status'], 'ready')

    async def test_discard_policy_and_generation_change_do_not_capture(self):
        for change in ({'generation': 2}, {'privacy': {'diagnostics': False, 'completed_turns': 'discard'}}):
            with store.transaction(self.root) as db:
                instance = store.require(db, 'instances', 'agent')
                instance['generation'] = 1
                instance.pop('privacy', None)
                instance.update(change)
                store.put(db, 'instances', 'agent', instance)
            with patch.object(cache_snapshots.control_socket, 'capture_residents') as capture:
                await cache_snapshots.capture(self.service, 'agent')
            capture.assert_not_called()

    async def test_private_operational_capture_retries_boundedly_without_error_text(self):
        with store.transaction(self.root) as db:
            instance = store.require(db, 'instances', 'agent')
            instance['privacy'] = {'diagnostics': False, 'completed_turns': 'retain'}
            store.put(db, 'instances', 'agent', instance)
        with patch.object(cache_snapshots.control_socket, 'capture_residents', side_effect=RuntimeError('SECRET-DIAGNOSTIC')) as capture:
            for _ in range(4):
                await cache_snapshots.capture(self.service, 'agent')
        self.assertEqual(capture.call_count, 3)
        self.assertEqual(self.receipt()['status'], 'failed')
        self.assertNotIn('SECRET', str(self.receipt()))
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertNotIn('SECRET', str(store.events(db, 'agent')))

    async def test_native_idle_event_requests_capture_without_output_text(self):
        with store.transaction(self.root) as db:
            store.emit(db, 'agent', 'native.turn.complete', {'id': 'idle'})
        after, count = native_events.drain(self.service, 0)
        self.assertEqual(count, 1)
        self.assertEqual(self.receipt()['boundary'], after)

    async def test_live_native_idle_commit_drives_capture_without_polling(self):
        captured = asyncio.Event()
        loop = asyncio.get_running_loop()
        def capture(*args):
            loop.call_soon_threadsafe(captured.set)
            return [{'owner': 'test:agent', 'name': 'opaque', 'tokens': 100, 'bytes': 200}]
        with store.transaction(self.root) as db:
            store.put(db, 'native_event_cursor', 'push', {'after': 0})
            db.execute("DELETE FROM records WHERE kind='idle_snapshots'")
        with patch.object(cache_snapshots.control_socket, 'capture_residents', side_effect=capture):
            task = asyncio.create_task(native_events.follow(self.service))
            try:
                await asyncio.sleep(0)
                with store.transaction(self.root) as db:
                    instance = store.require_instance_metadata(db, 'agent')
                    native_events.turn_complete(db, instance, {'id': 'idle-accepted', 'type': 'session.idle'})
                await asyncio.wait_for(captured.wait(), 1)
                await self.service['idle_snapshot_tasks']['agent']
                self.assertEqual(self.receipt()['status'], 'ready')
            finally:
                self.service['closing'] = True
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                lifecycle_push.close_watcher(self.service)

    async def test_memory_pressure_releases_only_snapshotted_idle_residents(self):
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=[{'owner': 'test:agent', 'name': 'opaque'}]):
            await cache_snapshots.capture(self.service, 'agent')
        calls = []
        def call(config, op, **body):
            calls.append((op, body))
            return {'owners': ['test:agent']} if op == 'residents' else {}
        with patch.object(cache_snapshots.control_socket, 'call', side_effect=call):
            self.assertTrue(await cache_snapshots.release_idle_resident(self.service, self.backend, 'other', 'native'))
        self.assertEqual(calls[-1], ('release_residents', {'owners': ['test:agent']}))

    async def test_interval_coalesces_across_restart_without_sliding_deadline(self):
        self.backend['idle_snapshot_interval_seconds'] = 3600
        with patch.object(cache_snapshots.control_socket, 'capture_residents',
                          return_value=[{'bytes': 100}]) as save:
            await cache_snapshots.capture(self.service, 'agent')
            first = self.receipt()['captured_at']
            for boundary in (2, 3, 4):
                with store.transaction(self.root) as db:
                    self.command(db, boundary)
            replacement = {**self.service, 'backend_locks': {}}
            with patch.object(cache_snapshots.time, 'time', return_value=first + 3599):
                self.assertEqual(cache_snapshots.schedule_pending(replacement), 1)
                await cache_snapshots.capture(replacement, 'agent')
                save.assert_called_once()
                self.assertEqual(self.receipt()['status'], 'pending')
            with patch.object(cache_snapshots.time, 'time', return_value=first + 3600):
                cache_snapshots.schedule_pending(replacement)
                await replacement['idle_snapshot_tasks']['agent']
            self.assertEqual(save.call_count, 2)
            self.assertEqual(self.receipt()['boundary'], 4)
            self.assertEqual(self.receipt()['status'], 'ready')

    async def test_interval_fences_inflight_save_but_not_new_generation(self):
        self.backend['idle_snapshot_interval_seconds'] = 3600
        def supersede(*args):
            with store.transaction(self.root) as db:
                self.command(db, 2)
            return [{'bytes': 100}]
        with patch.object(cache_snapshots.control_socket, 'capture_residents', side_effect=supersede):
            await cache_snapshots.capture(self.service, 'agent')
        self.assertEqual(self.receipt()['boundary'], 2)
        self.assertGreater(cache_snapshots.schedule_pending(self.service), 3500)
        with store.transaction(self.root) as db:
            instance = store.require(db, 'instances', 'agent')
            instance['generation'] += 1
            store.put(db, 'instances', 'agent', instance)
            self.command(db, 3)
        with patch.object(cache_snapshots.control_socket, 'capture_residents', return_value=[]) as save:
            await cache_snapshots.capture(self.service, 'agent')
            with store.transaction(self.root) as db:
                self.command(db, 4)
            await cache_snapshots.capture(self.service, 'agent')
            self.assertEqual(save.call_count, 2)
