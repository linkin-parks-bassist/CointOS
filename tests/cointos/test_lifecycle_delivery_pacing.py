"""Regression for lifecycle-observation floods delaying the runtime push cursor."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos import service, storage as dbs


class LifecycleDeliveryPacingTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifecycle_backlog_is_paced_retained_and_eventually_drained(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {}}
            subscriptions = {
                'child': {'id': 'job.lifecycle.child', 'stream': 'agent.lifecycle.child'},
                'replace': {'id': 'exhaustion.owner', 'action': 'respawn'},
            }
            with dbs.transaction(root) as db:
                for index in range(86):
                    db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                               (str(index), 'event-' + str(index), 'owner', 'child',
                                'pending', None, None))
                db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                           ('replace', 'exhaustion', 'owner', 'replace', 'pending', None, None))

            def pending():
                with contextlib.closing(dbs.connect(root)) as db:
                    return [dict(row) for row in db.execute(
                        "SELECT * FROM deliveries WHERE status='pending' ORDER BY rowid")]

            admitted = []

            async def deliver(_state, row):
                admitted.append(row['id'])
                with dbs.transaction(root) as db:
                    db.execute("UPDATE deliveries SET status='accepted' WHERE id=?", (row['id'],))

            with patch.object(service, 'deliver', deliver):
                await service._deliver_batch(state, pending(), subscriptions, respect_backoff=True)
                # The incident's 86-row lifecycle stream used to bypass both caps.
                self.assertEqual(len(admitted), 7)  # One replacement plus six observations.
                self.assertEqual(admitted[0], 'replace')
                self.assertEqual(len(pending()), 80)
                self.assertIn('delivery_retry_at', state)

                # Extra push ticks do not reopen the same subscription's window.
                await service._deliver_batch(state, pending(), subscriptions, respect_backoff=True)
                self.assertEqual(len(admitted), 7)
                for _ in range(14):
                    for entry in state['delivery_pacing'].values():
                        entry['start'] -= 11
                    await service._deliver_batch(state, pending(), subscriptions, respect_backoff=True)

            self.assertEqual(pending(), [])
            self.assertEqual(len(admitted), 87)
            self.assertEqual(len(set(admitted)), 87)
