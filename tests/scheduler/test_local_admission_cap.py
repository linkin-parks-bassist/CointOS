"""Fast tests for the local concurrency cap, queueing and KV snapshot swapping."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from cointos_scheduler import admission, inference_control, service, snapshot_manager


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

    def test_queue_is_ordered_by_priority_then_weight(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        pool.acquire('holder', priority=99)
        pool.acquire('low', priority=1, weight=1)
        pool.acquire('mid', priority=2, weight=1)
        pool.acquire('high', priority=2, weight=9)
        pool.acquire('top', priority=3, weight=1)

        self.assertEqual(pool.status()['queued_ids'], ['top', 'high', 'mid', 'low'])
        self.assertEqual(pool.release('holder').request_id, 'top')
        self.assertEqual(pool.release('top').request_id, 'high')
        self.assertEqual(pool.release('high').request_id, 'mid')
        self.assertEqual(pool.release('mid').request_id, 'low')

    def test_lower_priority_work_never_displaces_higher_priority(self):
        pool = admission.LocalAdmissionPool(max_concurrent=1)
        self.assertTrue(pool.acquire('important', priority=5).admitted)
        waiting = pool.acquire('background', priority=0, idle=True)
        self.assertTrue(waiting.queued)
        self.assertEqual(pool.status()['active_ids'], ['important'])
        self.assertEqual(pool.status()['queued_ids'], ['background'])

    def test_idle_slot_is_preferred_for_preemption(self):
        pool = admission.LocalAdmissionPool(max_concurrent=2)
        pool.acquire('busy', priority=0)
        pool.acquire('idle', priority=0, idle=True)
        result = pool.acquire('urgent', priority=1)
        self.assertTrue(result.admitted)
        self.assertEqual(result.evicted, ('idle',))
        self.assertEqual(pool.status()['active_ids'], ['busy', 'urgent'])

    def test_eviction_spills_kv_snapshot_to_disk_and_restores_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            pool = admission.LocalAdmissionPool(max_concurrent=1, snapshot_manager=manager)
            key = pool.snapshot_key('low')

            self.assertTrue(pool.acquire('low', priority=0, idle=True, snapshot=b'kv-low').admitted)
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
            restored = pool.acquire('low', priority=0, idle=True)
            self.assertTrue(restored.admitted)
            self.assertTrue(restored.restored)
            self.assertEqual(restored.snapshot, b'kv-low')
            self.assertEqual(manager.locate(key)[0], 'ram')

    def test_queued_request_restores_snapshot_on_reentry(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = _snapshot_manager(Path(tmp))
            pool = admission.LocalAdmissionPool(max_concurrent=1, snapshot_manager=manager)

            pool.acquire('low', priority=0, idle=True, snapshot=b'low-state')
            pool.acquire('high', priority=4)
            self.assertEqual(manager.locate(pool.snapshot_key('low'))[0], 'disk')

            waiting = pool.acquire('low', priority=0, idle=True)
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
            pool.acquire('', priority=0)
        with self.assertRaises(ValueError):
            pool.acquire('x', priority=1.5)
        with self.assertRaises(ValueError):
            pool.acquire('x', weight=0)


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


if __name__ == '__main__':
    unittest.main()
