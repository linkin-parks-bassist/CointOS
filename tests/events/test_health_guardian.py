import subprocess
import unittest
from unittest.mock import Mock
from agent_events.health_guardian import reconcile, service_command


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
