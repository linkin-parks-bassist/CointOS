"""Regression tests ensuring timer and startup sources are idempotent across retries."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from cointos import service, sources, storage as dbs


class TimerIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='timer-idemp-')
        self.addCleanup(self.tmp.cleanup)
        self.root = dbs.initialize(Path(self.tmp.name) / 'state')

    def test_timer_retry_at_later_wall_time_does_not_raise_publication_conflict(self):
        cfg = {
            'id': 'schedule.alpha.check',
            'kind': 'timer',
            'stream': 'agent.schedule.alpha',
            'at': '2026-12-17T10:00:00+00:00',
            'message': 'run check',
        }
        due = sources.parse_at(cfg['at'])
        obs1, _ = sources.timer(cfg, None, due + 0.1)
        obs2, _ = sources.timer(cfg, None, due + 5.7)
        self.assertEqual(len(obs1), 1)
        self.assertEqual(len(obs2), 1)
        self.assertEqual(obs1[0]['payload'], obs2[0]['payload'])
        self.assertNotIn('observed_at', obs1[0]['payload'])

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.schedule.alpha', {'id': 'agent.schedule.alpha'})
            ev1 = service.publish_tx(
                db, 'agent.schedule.alpha', obs1[0]['type'], obs1[0]['payload'],
                'source:schedule.alpha.check', f"source:schedule.alpha.check:{obs1[0]['key']}",
            )
            ev2 = service.publish_tx(
                db, 'agent.schedule.alpha', obs2[0]['type'], obs2[0]['payload'],
                'source:schedule.alpha.check', f"source:schedule.alpha.check:{obs2[0]['key']}",
            )
        self.assertEqual(ev1['id'], ev2['id'])


if __name__ == '__main__':
    unittest.main()
