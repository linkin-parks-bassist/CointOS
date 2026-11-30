"""Tests for standalone cointos-messenger daemon and cointos CLI helpers."""
import json
import tempfile
import unittest
from pathlib import Path

from agent_events import messenger, trial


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
        self.assertEqual(trial._service_units('cointel', []), ['agent-events@cointel.service'])
        self.assertEqual(trial._service_units('cointel', ['messenger', 'sidecar']), [
            'cointos-messenger.service', 'cointos-health-sidecar.service',
        ])
        self.assertEqual(trial._service_units('cointel', ['all']), [
            'agent-inference.service', 'agent-runtime@cointel.service',
            'agent-events@cointel.service', 'cointos-messenger.service',
            'cointos-health-sidecar.service',
        ])
        with self.assertRaises(ValueError):
            trial._service_units('cointel', ['bogus'])


if __name__ == '__main__':
    unittest.main()
