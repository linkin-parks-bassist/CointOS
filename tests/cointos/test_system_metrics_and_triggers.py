"""Tests for named system metrics, composable when conditions, metric sources, and derived-event cascades."""
from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path

from cointos import service as cointos_service, sources, storage as dbs, system_metrics


class SystemMetricsAndTriggersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='sys-metrics-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_catalog_groups_and_live_values(self):
        items = system_metrics.catalog(include_values=True)
        groups = {item['group'] for item in items}
        self.assertEqual(groups, {'gpu', 'memory', 'cpu', 'disk', 'network', 'scheduler', 'time'})
        by_name = {item['name']: item for item in items}
        self.assertIn('gpu.busy_percent', by_name)
        self.assertIn('memory.available_bytes', by_name)
        self.assertIn('cpu.load_1m', by_name)
        self.assertIn('disk.root.free_bytes', by_name)
        self.assertIn('scheduler.running', by_name)
        self.assertIsNotNone(by_name['cpu.count']['value'])
        self.assertIsNotNone(by_name['time.hour']['value'])

        gpu_only = system_metrics.catalog(include_values=False, group='gpu')
        self.assertTrue(gpu_only)
        self.assertTrue(all(item['group'] == 'gpu' and 'value' not in item for item in gpu_only))

    def test_composable_when_all_any_not_and_event_fields(self):
        cond = {
            'all': [
                {'metric': 'gpu.busy_percent', 'op': '<=', 'value': 5},
                {'any': [
                    {'metric': 'time.is_night', 'op': '==', 'value': 1},
                    {'metric': 'scheduler.queued', 'op': '==', 'value': 0},
                ]},
                {'not': {'metric': 'memory.used_percent', 'op': '>=', 'value': 95}},
                {'field': 'payload.priority_score', 'op': '>=', 'value': 10},
            ]
        }
        event = {'payload': {'priority_score': 12}}
        ok, obs = system_metrics.evaluate_when(
            cond,
            overrides={
                'gpu.busy_percent': 2.0,
                'time.is_night': 0.0,
                'scheduler.queued': 0.0,
                'memory.used_percent': 40.0,
            },
            event=event,
        )
        self.assertTrue(ok)
        self.assertEqual(obs['gpu.busy_percent'], 2.0)
        self.assertEqual(obs['payload.priority_score'], 12.0)

        # Memory spike flips the `not` clause to False
        ok2, _ = system_metrics.evaluate_when(
            cond,
            overrides={
                'gpu.busy_percent': 2.0,
                'time.is_night': 0.0,
                'scheduler.queued': 0.0,
                'memory.used_percent': 97.0,
            },
            event=event,
        )
        self.assertFalse(ok2)

        with self.assertRaises(ValueError):
            system_metrics.validate_when({'metric': 'gpu.made_up', 'op': '<=', 'value': 5})

    def test_metric_source_enter_sustain_exit_change_and_while_cooldown(self):
        cfg = {
            'when': {'metric': 'gpu.busy_percent', 'op': '<=', 'value': 5},
            'trigger': 'change',
            'for_seconds': 30.0,
            'message': 'GPU transitioned',
        }
        # Busy -> no transition
        obs, cur = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 80.0}}, None, 100.0)
        self.assertEqual(obs, [])
        self.assertFalse(cur['active'])

        # Brief idle dip at t=110 -> not sustained yet
        obs, cur = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 2.0}}, cur, 110.0)
        self.assertEqual(obs, [])
        self.assertEqual(cur['true_since'], 110.0)
        self.assertFalse(cur['active'])

        # Back to busy at t=120 -> resets true_since
        obs, cur = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 50.0}}, cur, 120.0)
        self.assertEqual(obs, [])
        self.assertIsNone(cur['true_since'])

        # Idle from t=200 -> t=230 (30s sustained) -> fires metric.entered once
        obs, cur = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 1.0}}, cur, 200.0)
        self.assertEqual(obs, [])
        obs, cur = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 1.0}}, cur, 230.0)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['type'], 'metric.entered')
        self.assertEqual(obs[0]['payload']['observed']['gpu.busy_percent'], 1.0)
        self.assertTrue(cur['active'])

        # Steady-state idle at t=240 -> no event and cursor unchanged (zero SQLite writes)
        obs2, cur2 = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 0.0}}, cur, 240.0)
        self.assertEqual(obs2, [])
        self.assertEqual(cur2, cur)

        # Busy again at t=250 -> fires metric.exited
        obs3, cur3 = sources.metric({**cfg, '_metric_overrides': {'gpu.busy_percent': 75.0}}, cur2, 250.0)
        self.assertEqual(len(obs3), 1)
        self.assertEqual(obs3[0]['type'], 'metric.exited')
        self.assertFalse(cur3['active'])

        # trigger='while' with cooldown_seconds=60
        wcfg = {
            'when': {'metric': 'gpu.busy_percent', 'op': '<=', 'value': 5},
            'trigger': 'while',
            'cooldown_seconds': 60.0,
        }
        obs, cur = sources.metric({**wcfg, '_metric_overrides': {'gpu.busy_percent': 2.0}}, None, 1000.0)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['type'], 'metric.matched')
        obs, cur = sources.metric({**wcfg, '_metric_overrides': {'gpu.busy_percent': 2.0}}, cur, 1030.0)
        self.assertEqual(obs, [])
        obs, cur = sources.metric({**wcfg, '_metric_overrides': {'gpu.busy_percent': 2.0}}, cur, 1061.0)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0]['type'], 'metric.matched')

    def test_deterministic_derived_event_cascade_and_cycle_guard(self):
        root = dbs.initialize(self.base / 'cascade')
        with dbs.transaction(root) as db:
            dbs.put(db, 'stations', 'st1', {'id': 'st1', 'directory': str(self.base)})
            dbs.put(db, 'identities', 'coin', {
                'id': 'coin', 'station': 'st1', 'publish': ['*'],
                'definition': {'subscribe': ['*']}, 'state': 'active',
            })
            for name in ('s.a', 's.b', 's.c'):
                dbs.put(db, 'streams', name, {'id': name, 'owner': 'coin'})

        svc = {'root': root, 'config': {}}
        actor = {'identity': 'coin', 'execution': 'coin', 'ephemeral': False}

        # Rule 1: s.a -> s.b only when payload.load <= 5 (model-free derived event)
        subs1 = cointos_service.event_subscriptions(svc, actor, {
            'streams': ['s.a'],
            'type': 'sensor.sample',
            'when': {'field': 'payload.load', 'op': '<=', 'value': 5},
            'result_stream': 's.b',
            'result_type': 'gpu.quiet',
            'emit_payload': {'stage': 'b'},
        })
        self.assertEqual(subs1[0]['action'], 'emit')

        # Rule 2: s.b -> s.c (chaining!)
        cointos_service.event_subscriptions(svc, actor, {
            'streams': ['s.b'],
            'type': 'gpu.quiet',
            'result_stream': 's.c',
            'result_type': 'queue.dispatch',
            'emit_payload': {'stage': 'c'},
        })

        # Agent subscribes to s.c to receive the final cascaded event
        cointos_service.event_subscriptions(svc, actor, {'streams': ['s.c']})

        with dbs.transaction(root) as db:
            # High load -> does NOT fire cascade
            cointos_service.publish_tx(db, 's.a', 'sensor.sample', {'load': 85}, 'coin', 'op-high')
            self.assertEqual(dbs.events(db, 's.b'), [])
            self.assertEqual(dbs.events(db, 's.c'), [])

            # Low load -> cascades s.a -> s.b -> s.c in one transaction, 0 model deliveries for s.a/s.b
            ev_a = cointos_service.publish_tx(db, 's.a', 'sensor.sample', {'load': 3}, 'coin', 'op-low')
            evs_b = dbs.events(db, 's.b')
            evs_c = dbs.events(db, 's.c')
            self.assertEqual(len(evs_b), 1)
            self.assertEqual(evs_b[0]['type'], 'gpu.quiet')
            self.assertEqual(evs_b[0]['causation'], ev_a['id'])
            self.assertEqual(evs_b[0]['payload']['stage'], 'b')
            self.assertEqual(len(evs_c), 1)
            self.assertEqual(evs_c[0]['type'], 'queue.dispatch')
            self.assertEqual(evs_c[0]['causation'], evs_b[0]['id'])
            self.assertEqual(evs_c[0]['payload']['stage'], 'c')

            # Only s.c created a pending delivery for 'coin'
            deliveries = db.execute('SELECT event, target FROM deliveries').fetchall()
            self.assertEqual(len(deliveries), 1)
            self.assertEqual(deliveries[0]['event'], evs_c[0]['id'])
            self.assertEqual(deliveries[0]['target'], 'coin')

        # Cycle guard: s.c -> s.b loop terminates cleanly at depth 8
        cointos_service.event_subscriptions(svc, actor, {
            'streams': ['s.c'],
            'type': 'queue.dispatch',
            'result_stream': 's.b',
            'result_type': 'gpu.quiet',
        })
        with dbs.transaction(root) as db:
            cointos_service.publish_tx(db, 's.a', 'sensor.sample', {'load': 1}, 'coin', 'op-cycle')
            # Depth cap prevents infinite recursion while still producing bounded derived events
            self.assertLessEqual(len(dbs.events(db, 's.b')), 10)
            self.assertLessEqual(len(dbs.events(db, 's.c')), 10)

    def test_shorthand_expressions_and_shared_ttl_cache_coalescing(self):
        from unittest import mock

        # Ergonomic shorthand strings parse to canonical AST and evaluate cleanly
        ok, obs = system_metrics.evaluate_when(
            'gpu.busy_percent <= 5 and not memory.used_percent >= 90 or payload.force == 1',
            overrides={'gpu.busy_percent': 3.0, 'memory.used_percent': 45.0},
            event={'payload': {'force': 0}},
        )
        self.assertTrue(ok)
        self.assertEqual(obs['gpu.busy_percent'], 3.0)

        # Shared TTL cache ensures 20 concurrent metric evaluations hit _read_host_metrics only ONCE
        system_metrics.clear_cache()
        fake_host = {'gpu.busy_percent': 4.0, 'memory.used_percent': 30.0}
        with mock.patch.object(system_metrics, '_read_host_metrics', return_value=fake_host) as mocked_read:
            for _ in range(20):
                matched, _ = system_metrics.evaluate_when('gpu.busy_percent <= 5')
                self.assertTrue(matched)
            self.assertEqual(mocked_read.call_count, 1)
        system_metrics.clear_cache()

        # Metric poll_seconds floor prevents accidental sub-second busy-poll storms
        from cointos import event_resources
        cfg = event_resources._configuration(
            {'config': {'poll_seconds': 1.0}},
            {'directory': str(self.base)},
            {'id': 'fast-metric', 'kind': 'metric', 'stream': 's.a', 'when': 'gpu.busy_percent <= 5', 'poll_seconds': 0.05},
        )
        self.assertEqual(cfg['poll_seconds'], 2.0)


if __name__ == '__main__':
    unittest.main()
