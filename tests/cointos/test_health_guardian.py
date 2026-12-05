import json
import subprocess
import unittest
from unittest.mock import Mock, patch
from cointos.health_guardian import read_window, reconcile, service_command


class GuardianTests(unittest.TestCase):
    def test_clean_stop_is_restored_without_touching_active_services(self):
        run = Mock(side_effect=[
            subprocess.CompletedProcess([], 0, 'active\n'),
            subprocess.CompletedProcess([], 3, 'inactive\n'),
            subprocess.CompletedProcess([], 0, ''),
        ])
        reconcile('operator', 1000, ['monitor.service', 'inference.service'], run)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(run.call_args.args[0], service_command(
            'operator', 1000, 'start', '--no-block', 'inference.service'))
        self.assertEqual(run.call_args.args[0][:4], ['/usr/sbin/runuser', '-u', 'operator', '--'])

    def test_loading_service_is_preserved(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0, 'activating\n'))
        reconcile('operator', 1000, ['inference.service'], run)
        self.assertEqual(run.call_count, 1)

    def test_window_requires_active_transient_and_future_bounded_expiry(self):
        with patch('cointos.health_guardian.time.time', return_value=1000), \
             patch('cointos.health_guardian.subprocess.run') as run:
            for transient, active, expiry, targets, valid in [
                ('yes', 'active', 1010, ['inference'], True),
                ('no', 'active', 1010, ['inference'], False),
                ('yes', 'inactive', 1010, ['inference'], False),
                ('yes', 'active', 1000, ['inference'], False),
                ('yes', 'active', 90000, ['inference'], False),
                ('yes', 'active', 1010, ['sidecar'], False),
            ]:
                record = dict(targets=targets, reason='test', expires_at=expiry)
                run.return_value = subprocess.CompletedProcess([], 0,
                    f'Transient={transient}\nActiveState={active}\nDescription={json.dumps(record)}\n')
                self.assertEqual(read_window(1000, 'demo', True), record if valid else None)
                self.assertIn('--system', run.call_args.args[0])

    def test_guardian_holds_clean_inactive_but_recovers_failure(self):
        run = Mock(side_effect=[subprocess.CompletedProcess([], 3, 'inactive'),
                                subprocess.CompletedProcess([], 3, 'failed'),
                                subprocess.CompletedProcess([], 0, '')])
        reconcile('operator', 1000, ['one', 'two'], run, held={'one', 'two'})
        self.assertEqual(run.call_count, 3)
        self.assertEqual(run.call_args.args[0][-1], 'two')
