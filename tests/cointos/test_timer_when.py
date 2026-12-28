"""Tests for model-free numeric file condition gates (`when`) on timer sources."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cointos import sources


class TimerWhenConditionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='timer-when-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_timer_skips_when_unmet_and_fires_with_observed_value_when_met(self):
        sensor = self.base / 'gpu_busy_percent'
        sensor.write_text('88\n')
        cfg = {
            'every_seconds': 60,
            'message': 'GPU idle patrol',
            'when': {'path': str(sensor), 'op': '<=', 'value': 5},
        }
        # Initial cursor setup before first due tick
        obs0, cur0 = sources.timer(cfg, None, 1000.0)
        self.assertEqual(obs0, [])
        self.assertEqual(cur0['next'], 1060.0)

        # Due at 1060.0 while GPU is 88% -> skipped, zero observations, cursor advances
        obs1, cur1 = sources.timer(cfg, cur0, 1065.0)
        self.assertEqual(obs1, [])
        self.assertEqual(cur1['next'], 1120.0)
        self.assertEqual(cur1['skipped'], 1)
        self.assertEqual(cur1['last_observed'], 88.0)
        self.assertEqual(cur1['last_skipped_at'], 1065.0)

        # GPU drops to 3% -> fires at 1120.0 with observed_value included
        sensor.write_text('3\n')
        obs2, cur2 = sources.timer(cfg, cur1, 1125.0)
        self.assertEqual(len(obs2), 1)
        self.assertEqual(obs2[0]['type'], 'timer.due')
        self.assertEqual(obs2[0]['payload']['observed_value'], 3.0)
        self.assertEqual(obs2[0]['payload']['condition_path'], str(sensor))
        self.assertEqual(obs2[0]['payload']['instruction'], 'GPU idle patrol')
        self.assertEqual(cur2['next'], 1180.0)

    def test_unreadable_or_non_numeric_file_fails_closed_without_waking(self):
        missing = self.base / 'nonexistent'
        cfg = {'every_seconds': 10, 'when': {'path': str(missing), 'op': '<=', 'value': 5}}
        obs, cur = sources.timer(cfg, {'next': 100.0}, 105.0)
        self.assertEqual(obs, [])
        self.assertEqual(cur['skipped'], 1)
        self.assertIsNone(cur['last_observed'])

        bad = self.base / 'bad'
        bad.write_text('not-a-number\n')
        cfg_bad = {'every_seconds': 10, 'when': {'path': str(bad), 'op': '<=', 'value': 5}}
        obs2, cur2 = sources.timer(cfg_bad, {'next': 100.0}, 105.0)
        self.assertEqual(obs2, [])
        self.assertEqual(cur2['skipped'], 1)
        self.assertIsNone(cur2['last_observed'])

    def test_validation_enforces_schema_and_root_boundaries(self):
        allowed = self.base / 'allowed'
        allowed.mkdir()
        secret = self.base / 'secret'
        secret.mkdir()
        ok_file = allowed / 'metric'
        ok_file.write_text('2')
        secret_file = secret / 'metric'
        secret_file.write_text('2')

        # Protected root refused
        with self.assertRaises(ValueError):
            sources.validate_when({'path': str(secret_file), 'op': '<=', 'value': 5},
                                  read_roots=[str(self.base)], forbidden_roots=[str(secret)])
        # Outside read_roots refused
        with self.assertRaises(ValueError):
            sources.validate_when({'path': str(secret_file), 'op': '<=', 'value': 5},
                                  read_roots=[str(allowed)])
        # Sysfs path allowed even with narrow read_roots (unless forbidden)
        spec = sources.validate_when(
            {'path': '/sys/class/drm/card1/device/gpu_busy_percent', 'op': '<=', 'value': 5},
            read_roots=[str(allowed)], forbidden_roots=[str(secret)],
        )
        self.assertEqual(spec['op'], '<=')
        # Bad operators / values rejected
        for bad in (
            {'path': str(ok_file), 'op': '~=', 'value': 5},
            {'path': str(ok_file), 'op': '<=', 'value': True},
            {'path': str(ok_file), 'op': '<=', 'value': float('nan')},
            {'path': str(ok_file), 'op': '<=', 'value': 5, 'extra': 1},
            {'path': '', 'op': '<=', 'value': 5},
        ):
            with self.assertRaises(ValueError):
                sources.validate_when(bad)


if __name__ == '__main__':
    unittest.main()
