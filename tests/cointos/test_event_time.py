"""Replays keep the original occurrence timestamp in the header."""
import json
from pathlib import Path
import tempfile
from datetime import datetime
import unittest

from cointos import context


class EventTime(unittest.TestCase):
    def test_spoken_fragment_replays_with_clock_and_without_path(self):
        event = dict(id='evt_42', seq=42, at=1795600000, stream='voice', type='partial',
                     publisher='mic', payload={'text': 'turn left'})
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                packet = context.packet(directory, {'id':'agent'}, [event], event)
                self.assertEqual(packet['text'], f"[#42 {datetime.fromtimestamp(event['at']).astimezone().isoformat()} voice partial @mic] turn left")
            self.assertEqual(json.loads((Path(directory)/'events/evt_42.json').read_text()), event)
