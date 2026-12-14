"""Fast unit tests for memory_guard, snapshot_manager, reasoning, performance, and repair."""
from __future__ import annotations

import json
import math
from pathlib import Path
import tempfile
import unittest

from cointos_scheduler import memory_guard, performance, reasoning, repair, snapshot_manager


REPO_ROOT = Path(__file__).resolve().parents[2]
GIB = 1024 * 1024 * 1024


class MemoryGuardTests(unittest.TestCase):
    def test_parse_and_read_meminfo(self):
        sample = (
            'MemTotal:       131072000 kB\n'
            'MemFree:         20000000 kB\n'
            'MemAvailable:    65536000 kB\n'
        )
        parsed = memory_guard.read_meminfo(reader=lambda: sample)
        self.assertEqual(parsed['mem_total_bytes'], 131072000 * 1024)
        self.assertEqual(parsed['mem_available_bytes'], 65536000 * 1024)

    def test_evaluate_pressure_normal(self):
        plan = memory_guard.evaluate_pressure(
            mem_available_bytes=10 * GIB,
            reserve_bytes=4 * GIB,
            snapshots=[{'id': 'snap-1', 'bytes': 2 * GIB}],
        )
        self.assertTrue(plan['ok'])
        self.assertEqual(plan['pressure'], 'normal')
        self.assertEqual(plan['headroom_bytes'], 6 * GIB)
        self.assertEqual(plan['actions'], [])

    def test_evaluate_pressure_ordered_shedding_and_unload(self):
        # Deficit of 3 GiB: 1 GiB snapshot + 1 GiB instance still leaves -1 GiB -> unload_model.
        plan = memory_guard.evaluate_pressure(
            mem_available_bytes=1 * GIB,
            reserve_bytes=4 * GIB,
            snapshots=[{'id': 's1', 'bytes': 1 * GIB}],
            background_instances=[{'id': 'inst-bg', 'bytes': 1 * GIB}],
        )
        self.assertFalse(plan['ok'])
        self.assertEqual(plan['pressure'], 'critical')
        self.assertEqual(plan['headroom_bytes'], -3 * GIB)
        self.assertEqual(
            plan['actions'],
            [
                {'action': 'shed_snapshot', 'id': 's1'},
                {'action': 'stop_instance', 'id': 'inst-bg'},
                {'action': 'unload_model'},
            ],
        )

    def test_evaluate_pressure_stops_early_when_headroom_recovered(self):
        plan = memory_guard.evaluate_pressure(
            mem_available_bytes=3 * GIB,
            reserve_bytes=4 * GIB,
            snapshots=[
                {'id': 's1', 'bytes': 2 * GIB},
                {'id': 's2', 'bytes': 2 * GIB},
            ],
            background_instances=[{'id': 'inst-1', 'bytes': 2 * GIB}],
        )
        self.assertFalse(plan['ok'])
        self.assertEqual(plan['pressure'], 'high')
        self.assertEqual(plan['actions'], [{'action': 'shed_snapshot', 'id': 's1'}])

    def test_memory_guard_check_and_act_executes_safely_and_records_history(self):
        meminfo = {'mem_total_bytes': 64 * GIB, 'mem_available_bytes': 1 * GIB}
        guard = memory_guard.MemoryGuard(
            reserve_bytes=4 * GIB,
            meminfo_reader=lambda: meminfo,
            clock=lambda: 1000.0,
        )
        calls: list[tuple] = []

        def shed(snap_id):
            calls.append(('shed', snap_id))

        def stop_fail(inst_id):
            calls.append(('stop', inst_id))
            raise RuntimeError('already stopped')

        def unload():
            calls.append(('unload',))

        telemetry = guard.check_and_act(
            shed_snapshot_fn=shed,
            stop_instance_fn=stop_fail,
            unload_model_fn=unload,
            snapshots=[{'id': 'snap-a', 'bytes': 1 * GIB}],
            background_instances=[{'id': 'bg-1', 'bytes': 1 * GIB}],
        )
        self.assertEqual(calls, [('shed', 'snap-a'), ('stop', 'bg-1'), ('unload',)])
        self.assertEqual(guard.pressure, 'critical')
        self.assertEqual(len(guard.history), 1)
        self.assertEqual(len(telemetry['errors']), 1)
        self.assertEqual(telemetry['errors'][0]['id'], 'bg-1')
        # Telemetry must be JSON-serializable.
        json.dumps(guard.telemetry())


class SnapshotManagerTests(unittest.TestCase):
    def test_lru_spill_promote_orphans_and_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            ram_dir = Path(tmp) / 'ram'
            disk_dir = Path(tmp) / 'disk'
            mgr = snapshot_manager.SnapshotManager(ram_dir, disk_dir, budget_bytes=100)

            mgr.put('a', b'x' * 60)
            mgr.put('b', b'y' * 40)
            self.assertEqual(mgr.telemetry(), {
                'ram_bytes': 100,
                'disk_bytes': 0,
                'budget_bytes': 100,
                'ram_count': 2,
                'disk_count': 0,
            })

            # Touch 'a' so 'b' becomes LRU, then insert 'c' (35 bytes) -> 'b' spills, 'a' stays.
            self.assertTrue(mgr.touch('a'))
            mgr.put('c', b'z' * 35)
            self.assertEqual(mgr.locate('b')[0], 'disk')
            self.assertEqual(mgr.locate('a')[0], 'ram')
            self.assertEqual(mgr.locate('c')[0], 'ram')
            self.assertEqual(mgr.telemetry()['ram_bytes'], 95)

            # Promote 'b' (40) back into RAM -> total would be 135 > 100, so LRU 'a' (60) spills.
            # (locate('a') above touched 'a', so touch 'c' first so 'a' is LRU.)
            self.assertTrue(mgr.touch('c'))
            promoted = mgr.promote('b')
            self.assertIsNotNone(promoted)
            self.assertEqual(promoted.parent, ram_dir)
            self.assertEqual(mgr.locate('b')[0], 'ram')
            self.assertEqual(mgr.locate('c')[0], 'ram')
            self.assertEqual(mgr.locate('a')[0], 'disk')
            self.assertEqual(mgr.telemetry()['ram_bytes'], 75)

            # Plant untracked orphan files in both tiers and clean them up.
            (ram_dir / 'orphan_ram.snap').write_bytes(b'12345')
            (disk_dir / 'orphan_disk.snap').write_bytes(b'67890')
            cleaned = mgr.cleanup_orphans(active_keys={'b', 'c'})
            self.assertIn('orphan_ram', cleaned['removed_ram'])
            self.assertIn('orphan_disk', cleaned['removed_disk'])
            self.assertIn('a', cleaned['removed_disk'])
            self.assertEqual(mgr.telemetry()['ram_count'], 2)
            self.assertEqual(mgr.telemetry()['disk_count'], 0)
            self.assertIsNone(mgr.promote('nonexistent'))


class ReasoningTests(unittest.TestCase):
    def test_effort_caps_and_resolve_cap(self):
        self.assertEqual(
            reasoning.EFFORT_CAPS,
            {'low': 1024, 'medium': 1536, 'high': 3072, 'xhigh': 4096},
        )
        self.assertEqual(reasoning.resolve_cap('LOW'), 1024)
        self.assertEqual(reasoning.resolve_cap('medium'), 1536)
        self.assertEqual(reasoning.resolve_cap('high'), 3072)
        self.assertEqual(reasoning.resolve_cap('xhigh'), 4096)
        self.assertEqual(reasoning.resolve_cap(512), 512)
        self.assertEqual(reasoning.resolve_cap('640'), 640)
        self.assertIsNone(reasoning.resolve_cap(None))

        import io
        from contextlib import redirect_stderr
        for bad in (0, -10, True, 'unknown'):
            buf = io.StringIO()
            with redirect_stderr(buf):
                self.assertIsNone(reasoning.resolve_cap(bad))
            self.assertIn('ignoring', buf.getvalue())

    def test_apply_reasoning_cap_does_not_mutate_input(self):
        original = {'model': 'qwen', 'messages': [{'role': 'user', 'content': 'hi'}]}
        updated = reasoning.apply_reasoning_cap(original, effort='high')
        self.assertNotIn('reasoning_max_tokens', original)
        self.assertEqual(updated['reasoning_max_tokens'], 3072)
        self.assertEqual(updated['reasoning']['max_tokens'], 3072)
        self.assertEqual(updated['reasoning']['effort'], 'high')

        overridden = reasoning.apply_reasoning_cap(original, effort='low', cap=900)
        self.assertEqual(overridden['reasoning_max_tokens'], 900)

    def test_is_incomplete_response(self):
        # Empty reply with finish_reason='stop' -> incomplete
        self.assertTrue(
            reasoning.is_incomplete_response({'message': {'content': ''}, 'finish_reason': 'stop'})
        )
        # Reasoning-only reply with finish_reason='stop' -> incomplete
        self.assertTrue(
            reasoning.is_incomplete_response({
                'message': {'content': '   ', 'reasoning_content': 'step 1...'},
                'finish_reason': 'stop',
            })
        )
        # Reasoning-only reply with finish_reason='length' -> NOT incomplete
        self.assertFalse(
            reasoning.is_incomplete_response({
                'message': {'content': '', 'reasoning_content': 'step 1...'},
                'finish_reason': 'length',
            })
        )
        # Tool call reply with empty content -> NOT incomplete
        self.assertFalse(
            reasoning.is_incomplete_response({
                'message': {'content': '', 'tool_calls': [{'id': 'tc1'}]},
                'finish_reason': 'tool_calls',
            })
        )
        # Normal content reply -> NOT incomplete
        self.assertFalse(
            reasoning.is_incomplete_response({
                'message': {'content': 'Final answer', 'reasoning_content': 'thought'},
                'finish_reason': 'stop',
            })
        )


class PerformanceTrackerTests(unittest.TestCase):
    def test_active_time_ewma_and_switch_snapshot(self):
        tracker = performance.PerformanceTracker(tau_seconds=10.0)

        # First generation sample seeds the EWMA directly.
        tracker.record_generation(tokens=100, seconds=2.0, draft_tokens=20, draft_accepted=15)
        snap = tracker.snapshot()
        self.assertAlmostEqual(snap['generation_tps'], 50.0)
        self.assertAlmostEqual(snap['mtp_acceptance_pct'], 75.0)

        # Second sample of 5s active duration updates with alpha = 1 - exp(-5/10).
        tracker.record_generation(tokens=500, seconds=5.0, draft_tokens=20, draft_accepted=20)
        alpha = 1.0 - math.exp(-5.0 / 10.0)
        expected_tps = alpha * 100.0 + (1.0 - alpha) * 50.0
        expected_mtp = alpha * 100.0 + (1.0 - alpha) * 75.0

        tracker.record_prefill(uncached_tokens=2000, seconds=1.0)
        tracker.record_switch(save_seconds=0.1, transfer_seconds=0.2, restore_seconds=0.3, restore_tier='disk')

        snap = tracker.snapshot()
        self.assertAlmostEqual(snap['generation_tps'], expected_tps)
        self.assertAlmostEqual(snap['mtp_acceptance_pct'], expected_mtp)
        self.assertAlmostEqual(snap['uncached_prefill_tps'], 2000.0)
        self.assertEqual(snap['last_switch']['restore_tier'], 'disk')
        self.assertAlmostEqual(snap['last_switch']['total_seconds'], 0.6)
        self.assertEqual(snap['counts']['switch_count'], 1)
        json.dumps(snap)


class RepairHelperTests(unittest.TestCase):
    def test_skips_when_install_lock_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / 'install.lock'
            receipt_path = Path(tmp) / 'repair-receipt.json'
            calls: list[list[str]] = []

            def runner(argv):
                calls.append(argv)
                return (0, '', '')

            with repair.InstallLock(lock_path, owner='install') as acquired:
                self.assertTrue(acquired)
                receipt = repair.run_repair(
                    units=('cointos-inference.service',),
                    lock_path=lock_path,
                    receipt_path=receipt_path,
                    runner=runner,
                    clock=lambda: 1234.0,
                )

            self.assertEqual(receipt['status'], 'skipped_install_lock')
            self.assertEqual(calls, [])
            saved = json.loads(receipt_path.read_text(encoding='utf-8'))
            self.assertEqual(saved['status'], 'skipped_install_lock')

    def test_bounded_recovery_and_degraded_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / 'install.lock'
            receipt_path = Path(tmp) / 'repair-receipt.json'

            # Unit A recovers after 1 restart; Unit B stays failed and hits max_restarts=1.
            states = {
                'unit-a.service': [
                    'LoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\nNRestarts=2\n',
                    'LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\nNRestarts=3\n',
                ],
                'unit-b.service': [
                    'LoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\nNRestarts=5\n',
                    'LoadState=loaded\nActiveState=failed\nSubState=failed\nResult=exit-code\nNRestarts=6\n',
                ],
            }
            restarts: list[str] = []

            def runner(argv):
                if argv[:3] == ['systemctl', '--user', 'show']:
                    unit = argv[3]
                    return (0, states[unit].pop(0), '')
                if argv[:2] == ['journalctl', '--user']:
                    return (0, 'line1 error\nline2 traceback\n', '')
                if argv[:3] == ['systemctl', '--user', 'restart']:
                    restarts.append(argv[3])
                    return (0, '', '')
                return (0, '', '')

            receipt = repair.run_repair(
                units=('unit-a.service', 'unit-b.service'),
                lock_path=lock_path,
                receipt_path=receipt_path,
                max_restarts=1,
                runner=runner,
                clock=lambda: 2000.0,
            )
            self.assertEqual(receipt['status'], 'degraded')
            self.assertEqual(restarts, ['unit-a.service', 'unit-b.service'])
            self.assertEqual(receipt['units']['unit-a.service']['action'], 'recovered')
            self.assertEqual(receipt['units']['unit-b.service']['action'], 'unrecovered')
            self.assertEqual(receipt['units']['unit-b.service']['restarts_attempted'], 1)
            self.assertEqual(receipt['units']['unit-b.service']['logs'], ['line1 error', 'line2 traceback'])

    def test_systemd_repair_unit_file(self):
        unit_file = REPO_ROOT / 'systemd' / 'cointos-repair.service'
        text = unit_file.read_text(encoding='utf-8')
        self.assertIn('Type=oneshot', text)
        self.assertIn('%h/Projects/CointOS/.venv/bin/python -m cointos_scheduler.repair', text)


if __name__ == '__main__':
    unittest.main()
