from datetime import datetime
from zoneinfo import ZoneInfo
import unittest

from agent_events import cron


class CronTransitions(unittest.TestCase):
    def test_half_hour_spring_gap_orders_candidates_by_instant(self):
        zone=ZoneInfo('Australia/Lord_Howe')
        start=datetime(2026,10,4,1,59,tzinfo=zone).timestamp()
        first=datetime(2026,10,4,2,30,tzinfo=zone).timestamp()
        normalized=datetime(2026,10,4,2,15,tzinfo=zone).timestamp()
        self.assertEqual(datetime.fromtimestamp(normalized,zone).strftime('%H:%M'),'02:45')
        self.assertGreater(normalized,first)
        self.assertEqual(cron.after('15,30 2 * * *','Australia/Lord_Howe',start),first)
        self.assertEqual(cron.after('15,30 2 * * *','Australia/Lord_Howe',first),normalized)
