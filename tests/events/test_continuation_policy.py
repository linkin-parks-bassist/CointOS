"""Generated per-agent continuation policy, without native servers or inference."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_events import context


class ContinuationPolicy(unittest.TestCase):
    def packet(self, config):
        with tempfile.TemporaryDirectory() as directory:
            event = {'id': 'generated', 'seq': 1, 'at': 1, 'stream': 'test',
                     'type': 'test', 'publisher': 'test', 'payload': {'text': 'generated'}}
            with patch.object(context, 'register', return_value=Path(directory)), patch.object(
                    context, 'configuration', return_value=(config, 'generated')):
                return context.packet(directory, {}, [event], event)['context']

    def test_recent_continuation_default_and_agent_override(self):
        self.assertEqual(self.packet({})['continuation_seconds'], 900)
        for seconds in (0, 60, 15.5):
            with self.subTest(seconds=seconds):
                self.assertEqual(self.packet({'continuation_seconds': seconds})['continuation_seconds'], seconds)

    def test_invalid_policy_is_not_silently_treated_as_a_cold_wake(self):
        for invalid in (True, -1, float('nan'), float('inf'), '900'):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.packet({'continuation_seconds': invalid})
