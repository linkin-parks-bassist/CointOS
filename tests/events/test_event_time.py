"""Readable event clocks stay stable across history reuse and retries."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_events import context


class EventTime(unittest.TestCase):
    def test_occurrence_timestamp_has_date_and_timezone(self):
        text=context.readable_time(1795600000)
        value=datetime.fromisoformat(text)
        self.assertIsNotNone(value.utcoffset())
        self.assertEqual(int(value.timestamp()),1795600000)

    def test_preparation_clock_is_frozen_not_a_prefix_rewrite(self):
        event={'id':'generated','seq':1,'at':1795600000,'stream':'test','type':'test',
               'publisher':'test','payload':{'text':'Generated event'}}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'events/generated.json'
            with patch.object(context.time,'time',return_value=1795600010):
                first=context.delivery_brief(root,event,path,8192,current=True)
            with patch.object(context.time,'time',return_value=1795600500):
                self.assertEqual(context.delivery_brief(root,event,path,8192,current=True),first)
                self.assertEqual(context.delivery_brief(root,event,path,8192,current=False),first)
            self.assertIn('Context prepared at: '+context.readable_time(1795600010),first)
            unseen={**event,'id':'never-delivered'}
            historical=context.delivery_brief(root,unseen,path,8192,current=False)
            self.assertNotIn('Context prepared at:',historical)
            self.assertNotIn('Context prepared at:',context.brief(event,path))
