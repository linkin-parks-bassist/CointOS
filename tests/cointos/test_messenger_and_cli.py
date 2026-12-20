"""Tests for standalone cointos-messenger daemon and cointos CLI helpers."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from cointos import messenger, trial


class MessengerAndCliTests(unittest.TestCase):
    def test_messenger_send_dedup_and_spool_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state'
            env_file = Path(tmp) / 'bot.env'
            env_file.write_text('AGENT_TELEGRAM_BOT_TOKEN=fake-token\n', encoding='utf-8')
            sent_calls = []

            def fake_sender(token, chat_id, text):
                sent_calls.append((token, chat_id, text))
                return [{'ok': True}]

            core = messenger.MessengerCore(
                state_dir=state,
                bot_envs={'default': env_file, 'alpha': env_file},
                default_chat_id=12345,
                dedup_window_seconds=10.0,
                sender=fake_sender,
            )
            self.assertTrue(core.authorized('Bearer ' + core._token))
            self.assertFalse(core.authorized('Bearer wrong'))

            r1 = core.send({'bot': 'alpha', 'sender': 'health-sidecar', 'text': 'hello operator', 'id': 'k1'})
            self.assertTrue(r1['ok'])
            self.assertFalse(r1['deduped'])
            self.assertEqual(len(sent_calls), 1)
            self.assertEqual(sent_calls[0][2], '[health-sidecar] hello operator')

            # Idempotency key dedup
            r2 = core.send({'bot': 'alpha', 'sender': 'health-sidecar', 'text': 'hello operator', 'id': 'k1'})
            self.assertTrue(r2['deduped'])
            self.assertEqual(len(sent_calls), 1)

            # Exact recent-message dedup without id
            r3 = core.send({'bot': 'alpha', 'sender': 'health-sidecar', 'text': 'hello operator'})
            self.assertTrue(r3['deduped'])
            self.assertEqual(len(sent_calls), 1)

            # Transient failure spools and drains cleanly on retry
            failing = {'fail': True}
            def flaky_sender(token, chat_id, text):
                if failing['fail']:
                    raise OSError('network unreachable')
                sent_calls.append((token, chat_id, text))
                return [{'ok': True}]

            core._sender = flaky_sender
            r4 = core.send({'bot': 'alpha', 'text': 'alert 2'})
            self.assertFalse(r4['ok'])
            self.assertTrue(r4['queued'])
            self.assertEqual(core.health()['queued'], 1)

            failing['fail'] = False
            delivered = core.drain_spool_once()
            self.assertEqual(delivered, 1)
            self.assertEqual(core.health()['queued'], 0)
            self.assertEqual(len(sent_calls), 2)

    def test_cli_service_unit_resolution(self):
        self.assertEqual(trial._service_units('cointel', []), ['cointos@cointel.service'])
        self.assertEqual(trial._service_units('cointel', ['messenger', 'sidecar']), [
            'cointos-messenger.service', 'cointos-health-sidecar.service',
        ])
        self.assertEqual(trial._service_units('cointel', ['all']), [
            'cointos-inference.service', 'cointos-scheduler@cointel.service',
            'cointos@cointel.service', 'cointos-messenger.service',
            'cointos-health-sidecar.service',
        ])
        with self.assertRaises(ValueError):
            trial._service_units('cointel', ['bogus'])

    def test_cli_restart_declares_maintenance_for_restarted_services(self):
        with patch.object(trial, 'PROFILE', 'cointel'):
            self.assertEqual(trial._restart_targets([
                'cointos-inference.service', 'cointos-scheduler@cointel.service',
                'cointos@cointel.service', 'cointos-messenger.service',
                'cointos-health-sidecar.service',
            ]), ['cointos', 'inference', 'scheduler'])
            self.assertEqual(trial._restart_targets(['cointos-messenger.service']), [])

    def test_scheduler_restart_covers_part_of_controller_in_both_profiles(self):
        for profile, unit in [('trial', 'cointos-scheduler-trial.service'),
                              ('demo', 'cointos-scheduler@demo.service')]:
            with self.subTest(profile=profile), patch.object(trial, 'PROFILE', profile), \
                 patch.object(trial, 'wait') as wait, patch.object(trial.time, 'sleep') as sleep:
                self.assertEqual(trial._restart_targets([unit]), ['cointos', 'scheduler'])
                trial.await_restart([unit])
                self.assertEqual(wait.call_args_list, [call(trial.RURL), call(trial.EURL)])
                sleep.assert_called_once_with(trial.SETTLE_SECONDS)

    def test_cli_restart_waits_for_health_then_settle(self):
        with patch.object(trial, 'PROFILE', 'cointel'), \
             patch.object(trial, 'RURL', 'http://runtime-fixture'), \
             patch.object(trial, 'EURL', 'http://events-fixture'), \
             patch.object(trial, 'wait') as wait, \
             patch.object(trial.time, 'sleep') as sleep:
            trial.await_restart([
                'cointos-inference.service', 'cointos@cointel.service',
                'cointos-messenger.service',
            ])
        self.assertEqual(wait.call_args_list, [
            call('http://127.0.0.1:8731'), call('http://events-fixture'),
        ])
        sleep.assert_called_once_with(trial.SETTLE_SECONDS)

    def test_cli_restart_wraps_restart_in_declared_window(self):
        with patch.object(trial, 'restart_window') as restart_window, \
             patch.object(trial, '_systemctl_user') as systemctl, \
             patch.object(trial, 'await_restart') as await_restart, \
             patch('builtins.print'):
            restart_window.return_value.__enter__.return_value = None
            with patch.object(trial.sys, 'argv', ['cointos', 'restart', 'inference', '--profile', 'trial']):
                trial.main()
        self.assertEqual(restart_window.call_args.args[:2], ('trial', ['inference']))
        self.assertEqual(systemctl.call_args_list, [
            call(['daemon-reload']), call(['restart', 'cointos-inference.service']),
        ])
        await_restart.assert_called_once_with(['cointos-inference.service'])


if __name__ == '__main__':
    unittest.main()
