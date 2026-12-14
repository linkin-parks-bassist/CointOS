"""Regression tests for deduplicating overlapping model-facing event deliveries."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cointos import service, storage as dbs


class DeliveryDeduplicationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        dbs.initialize(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_overlapping_schedule_subscriptions_produce_single_model_facing_delivery(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.schedule.alpha', {'id': 'agent.schedule.alpha'})
            dbs.put(db, 'subscriptions', 'agent.schedule.alpha', {
                'id': 'agent.schedule.alpha',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'subscription.alpha.weekday-6pm-report', {
                'id': 'subscription.alpha.weekday-6pm-report',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
                'equals': {'publisher': 'source:schedule.alpha.weekday-6pm-report'},
            })
            event = service.publish_tx(
                db,
                'agent.schedule.alpha',
                'timer.due',
                {'message': 'run report'},
                'source:schedule.alpha.weekday-6pm-report',
                'op-1',
            )
            rows = db.execute(
                'SELECT id, target, subscription, status FROM deliveries WHERE event=?',
                (event['id'],),
            ).fetchall()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['target'], 'alpha')
        self.assertEqual(rows[0]['subscription'], 'agent.schedule.alpha')
        self.assertEqual(rows[0]['status'], 'pending')

    def test_overlapping_model_facing_subscriptions_preserve_require_ack(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'inbox.alpha', {'id': 'inbox.alpha'})
            dbs.put(db, 'subscriptions', 'a.wildcard', {
                'id': 'a.wildcard',
                'stream': 'inbox.alpha',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'z.acked', {
                'id': 'z.acked',
                'stream': 'inbox.alpha',
                'target': 'alpha',
                'equals': {'payload.route': 'bound'},
                'require_ack': True,
            })
            event = service.publish_tx(
                db,
                'inbox.alpha',
                'message.received',
                {'route': 'bound'},
                'source:inbox',
                'op-ack',
            )
            rows = db.execute(
                'SELECT id, subscription FROM deliveries WHERE event=?',
                (event['id'],),
            ).fetchall()
            acks = db.execute(
                'SELECT delivery, ack_required FROM delivery_acks WHERE delivery=?',
                (rows[0]['id'],),
            ).fetchall()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['subscription'], 'z.acked')
        self.assertEqual(len(acks), 1)
        self.assertEqual(acks[0]['ack_required'], 1)

    def test_non_model_facing_subscriptions_are_not_deduplicated_against_model_facing(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.schedule.alpha', {'id': 'agent.schedule.alpha'})
            dbs.put(db, 'subscriptions', 'agent.schedule.alpha', {
                'id': 'agent.schedule.alpha',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'subscription.alpha.redundant', {
                'id': 'subscription.alpha.redundant',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
                'equals': {'publisher': 'source:schedule.alpha.job'},
            })
            dbs.put(db, 'subscriptions', 'subscription.alpha.spawn', {
                'id': 'subscription.alpha.spawn',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
                'action': 'spawn',
                'equals': {'publisher': 'source:schedule.alpha.job'},
            })
            dbs.put(db, 'subscriptions', 'subscription.alpha.cond', {
                'id': 'subscription.alpha.cond',
                'stream': 'agent.schedule.alpha',
                'target': 'alpha',
                'condition': 'is urgent',
                'result_stream': 'agent.schedule.alpha',
            })
            dbs.put(db, 'subscriptions', 'subscription.alpha.sink', {
                'id': 'subscription.alpha.sink',
                'stream': 'agent.schedule.alpha',
                'sink': 'audit.sink',
            })
            event = service.publish_tx(
                db,
                'agent.schedule.alpha',
                'timer.due',
                {'message': 'tick'},
                'source:schedule.alpha.job',
                'op-mixed',
            )
            subs = {
                row['subscription']
                for row in db.execute(
                    'SELECT subscription FROM deliveries WHERE event=?',
                    (event['id'],),
                ).fetchall()
            }

        self.assertEqual(
            subs,
            {
                'agent.schedule.alpha',
                'subscription.alpha.spawn',
                'subscription.alpha.cond',
                'subscription.alpha.sink',
            },
        )

    def test_distinct_recipients_and_executions_each_receive_delivery(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'shared.stream', {'id': 'shared.stream'})
            dbs.put(db, 'subscriptions', 'sub.alpha.1', {
                'id': 'sub.alpha.1',
                'stream': 'shared.stream',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'sub.alpha.2', {
                'id': 'sub.alpha.2',
                'stream': 'shared.stream',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'sub.beta', {
                'id': 'sub.beta',
                'stream': 'shared.stream',
                'target': 'beta',
            })
            dbs.put(db, 'subscriptions', 'sub.alpha.exec1.a', {
                'id': 'sub.alpha.exec1.a',
                'stream': 'shared.stream',
                'target': 'alpha',
                'execution': 'event_1',
            })
            dbs.put(db, 'subscriptions', 'sub.alpha.exec1.b', {
                'id': 'sub.alpha.exec1.b',
                'stream': 'shared.stream',
                'target': 'alpha',
                'execution': 'event_1',
            })
            dbs.put(db, 'subscriptions', 'sub.alpha.exec2', {
                'id': 'sub.alpha.exec2',
                'stream': 'shared.stream',
                'target': 'alpha',
                'execution': 'event_2',
            })
            event = service.publish_tx(
                db,
                'shared.stream',
                'ping',
                {},
                'source:test',
                'op-multi',
            )
            subs = {
                row['subscription']
                for row in db.execute(
                    'SELECT subscription FROM deliveries WHERE event=?',
                    (event['id'],),
                ).fetchall()
            }

        self.assertEqual(
            subs,
            {'sub.alpha.1', 'sub.beta', 'sub.alpha.exec1.a', 'sub.alpha.exec2'},
        )

    def test_multiple_require_ack_subscriptions_preserved_while_unacked_overlap_dropped(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'work', {'id': 'work'})
            dbs.put(db, 'subscriptions', 'watch.unacked', {
                'id': 'watch.unacked',
                'stream': 'work',
                'target': 'alpha',
            })
            dbs.put(db, 'subscriptions', 'watch.ack.1', {
                'id': 'watch.ack.1',
                'stream': 'work',
                'target': 'alpha',
                'require_ack': True,
            })
            dbs.put(db, 'subscriptions', 'watch.ack.2', {
                'id': 'watch.ack.2',
                'stream': 'work',
                'target': 'alpha',
                'type': 'changed',
                'require_ack': True,
            })
            event = service.publish_tx(
                db,
                'work',
                'changed',
                {},
                'source:test',
                'op-multi-ack',
            )
            subs = {
                row['subscription']
                for row in db.execute(
                    'SELECT subscription FROM deliveries WHERE event=?',
                    (event['id'],),
                ).fetchall()
            }

        self.assertEqual(subs, {'watch.ack.1', 'watch.ack.2'})


if __name__ == '__main__':
    unittest.main()
