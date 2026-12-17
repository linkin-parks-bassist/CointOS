import json
import subprocess
import unittest
from unittest.mock import Mock, patch
from cointos.health_guardian import read_window, reconcile, restart_window, service_command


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
                run.side_effect = [
                    subprocess.CompletedProcess([], 0,
                        'cointos-maintenance-1000-demo.service loaded active running test\n'),
                    subprocess.CompletedProcess([], 0,
                        f'Transient={transient}\nActiveState={active}\nDescription={json.dumps(record)}\n'),
                ]
                self.assertEqual(read_window(1000, 'demo', True), record if valid else None)
                self.assertIn('--system', run.call_args.args[0])

    def test_window_returns_none_without_show_when_unit_is_not_active(self):
        with patch('cointos.health_guardian.subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, '')
            self.assertIsNone(read_window(1000, 'demo', False))
            self.assertEqual(run.call_count, 1)
            self.assertIn('list-units', run.call_args.args[0])

    def test_guardian_holds_clean_inactive_but_recovers_failure(self):
        run = Mock(side_effect=[subprocess.CompletedProcess([], 3, 'inactive'),
                                subprocess.CompletedProcess([], 3, 'failed'),
                                subprocess.CompletedProcess([], 0, '')])
        reconcile('operator', 1000, ['one', 'two'], run, held={'one', 'two'})
        self.assertEqual(run.call_count, 3)
        self.assertEqual(run.call_args.args[0][-1], 'two')


class RestartWindowTests(unittest.TestCase):
    def test_declares_and_ends_window_for_restarted_services(self):
        with patch('cointos.health_guardian.read_window', return_value=None), \
             patch('cointos.health_guardian.maintenance') as maintenance:
            maintenance.side_effect = lambda *args: {
                'targets': ['inference'], 'reason': 'restart', 'expires_at': 1}
            with restart_window('demo', ['inference', 'messenger'], 'restart') as record:
                self.assertEqual(record['targets'], ['inference'])
                self.assertEqual(maintenance.call_args.args[:3],
                                 ('begin', 'demo', ['inference']))
        self.assertEqual(maintenance.call_args.args, ('end', 'demo', None, None, None))
        self.assertEqual(maintenance.call_count, 2)

    def test_reuses_existing_window_without_ending_it(self):
        window = {'targets': ['scheduler'], 'reason': 'operator', 'expires_at': 2}
        with patch('cointos.health_guardian.read_window', return_value=window), \
             patch('cointos.health_guardian.maintenance') as maintenance:
            with restart_window('demo', ['inference'], 'restart') as record:
                self.assertEqual(record, window)
        maintenance.assert_not_called()

    def test_units_without_maintenance_target_declare_nothing(self):
        with patch('cointos.health_guardian.read_window') as read, \
             patch('cointos.health_guardian.maintenance') as maintenance:
            with restart_window('demo', ['messenger'], 'restart') as record:
                self.assertIsNone(record)
        read.assert_not_called()
        maintenance.assert_not_called()

    def test_failed_restart_leaves_window_to_expire(self):
        with patch('cointos.health_guardian.read_window', return_value=None), \
             patch('cointos.health_guardian.maintenance') as maintenance:
            maintenance.side_effect = lambda *args: {
                'targets': ['inference'], 'reason': 'restart', 'expires_at': 3}
            with self.assertRaises(RuntimeError):
                with restart_window('demo', ['inference'], 'restart'):
                    raise RuntimeError('service did not become healthy')
        self.assertEqual([c.args[0] for c in maintenance.call_args_list], ['begin'])
