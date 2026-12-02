"""Per-subscription event acknowledgement, retention and replay.

These tests keep the scheduler/runtime out of the process: a scripted runtime
records admitted inputs and the SQLite state root is a fresh temporary file.
"""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cointos import knowledge, mcp, service, storage as dbs
from tests.cointos.test_delivery_tick_recovery import ScriptedRuntime, _seed_identity


class EventAckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='event-ack-')
        self.addCleanup(self.tmp.cleanup)
        self.root = dbs.initialize(Path(self.tmp.name) / 'events')
        work = Path(self.tmp.name) / 'work'
        work.mkdir()
        global_tree = Path(self.tmp.name) / 'global' / '.knowledge'
        global_tree.mkdir(parents=True)
        self.state = {
            'root': self.root,
            'url': 'http://generated.invalid',
            'token': 'generated-token',
            'config': {'poll_seconds': 0.1, 'global_tree': str(global_tree)},
            'delivery_lock': asyncio.Lock(),
            'source_locks': {},
            'source_tasks': {},
            'closing': False,
            'runtime_synced': True,
            'identity_scheduling_synced': True,
            'last_prune_at': time.monotonic(),
        }
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(work), 'tools': [], 'knowledge': False})
            for stream in ('agent.messages', 'agent.jobs', 'agent.lifecycle', 'work'):
                dbs.put(db, 'streams', stream, {'id': stream})
        self.rt = ScriptedRuntime()
        for patcher in (
            patch.object(service, 'runtime', self.rt),
            patch.object(knowledge, 'bootstrap', lambda directory, context='', global_tree=None:
                (Path(directory) / '.knowledge').mkdir(parents=True, exist_ok=True)),
            patch.object(knowledge, 'startup', lambda directory, value, global_tree=None: 'generated'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def identity(self, ident, instance=None):
        record = _seed_identity(self.state, ident, instance=instance)
        self.rt.add_instance(record['instance'], state='idle')
        return record

    def actor(self, record):
        return {'execution': record['instance'], 'identity': record['id'], 'ephemeral': False}

    def subscribe(self, ident, target, **options):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'subscriptions', ident, {'id': ident, 'stream': 'work',
                'target': target, 'enabled': True, 'require_ack': True, **options})

    def publish(self, ident='event-1', kind='changed'):
        return service.publish(self.state, {'stream': 'work', 'type': kind,
            'payload': {'text': 'work item'}, 'id': ident})

    def deliveries(self):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return [dict(row) for row in db.execute(
                'SELECT d.*, COALESCE(a.ack_required,0) AS ack_required, a.acked_at, '
                'a.ack_execution, COALESCE(a.replay,0) AS replay FROM deliveries d '
                'LEFT JOIN delivery_acks a ON a.delivery=d.id ORDER BY d.rowid')]

    def requests(self, execution):
        return self.rt.requests.get(execution, {})

    async def test_ack_is_per_subscription_and_accepts_one_line_service_call(self):
        librarian = self.identity('librarian')
        self.subscribe('watch.changed', 'librarian', type='changed')
        self.subscribe('watch.all', 'librarian')

        self.publish()
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        rows = self.deliveries()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row['status'] == 'accepted' and row['ack_required'] for row in rows))
        self.assertTrue(all(row['acked_at'] is None for row in rows))
        first, second = rows
        for row in rows:
            self.assertTrue(any(row['id'] in (item.get('text') or '') and item.get('delivery_id') == row['id']
                                for item in self.requests(librarian['instance']).values()))

        result = await service.tool(self.state, self.actor(librarian), 'ack_event',
                                    {'delivery_id': first['id']})
        self.assertEqual(result['acknowledged'], [first['id']])

        rows = {row['id']: row for row in self.deliveries()}
        self.assertIsNotNone(rows[first['id']]['acked_at'])
        self.assertIsNone(rows[second['id']]['acked_at'])

        again = await service.tool(self.state, self.actor(librarian), 'ack_event',
                                   {'delivery_id': [second['id'], first['id']]})
        self.assertEqual(again['acknowledged'], [second['id']])
        self.assertEqual({item['status'] for item in again['deliveries']}, {'acked', 'already_acked'})
        self.assertTrue(all(row['acked_at'] is not None for row in self.deliveries()))

        catalog = {tool['name']: tool for tool in mcp.TOOLS}
        self.assertIn('ack_event', catalog)
        self.assertIn('delivery_id', catalog['ack_event']['inputSchema']['required'])
        self.assertIn('require_ack', catalog['subscribe_events']['inputSchema']['properties'])

    async def test_unacknowledged_delivery_is_replayed_after_controller_restart_once(self):
        librarian = self.identity('librarian')
        self.subscribe('watch', 'librarian')

        self.publish()
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        first = self.deliveries()[0]
        self.assertEqual(first['status'], 'accepted')
        self.assertEqual(first['replay'], 0)
        self.assertEqual(len(self.requests(librarian['instance'])), 1)

        # startup() sets this durable restart marker; exactly one replay follows.
        self.state['ack_replay_pending'] = True
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        replay = self.deliveries()[0]
        self.assertEqual(replay['status'], 'accepted')
        self.assertEqual(replay['replay'], 1)
        ids = list(self.requests(librarian['instance']))
        self.assertEqual(len(ids), 2)
        self.assertTrue(any(':replay:1' in ident for ident in ids))

        await service.tool(self.state, self.actor(librarian), 'ack_event', {'delivery_id': replay['id']})
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        self.assertEqual(len(self.requests(librarian['instance'])), 2)
        self.assertEqual(self.deliveries()[0]['replay'], 1)

    async def test_context_exhaustion_replacement_replays_only_the_unacked_subscription(self):
        librarian = self.identity('librarian')
        self.subscribe('watch.acked', 'librarian', type='changed')
        self.subscribe('watch.pending', 'librarian')

        self.publish()
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        rows = {row['subscription']: row for row in self.deliveries()}
        self.assertEqual(len(rows), 2)
        await service.tool(self.state, self.actor(librarian), 'ack_event',
                           {'delivery_id': rows['watch.acked']['id']})

        # Simulate the replacement execution a context-exhaustion respawn binds.
        old = librarian['instance']
        replacement = service.execution(self.state, 'identity:librarian:replacement')
        self.rt.add_instance(replacement, state='idle')
        with dbs.transaction(self.root) as db:
            record = dbs.require(db, 'identities', 'librarian')
            record['instance'] = replacement
            dbs.put(db, 'identities', 'librarian', record)
            dbs.put(db, 'actors', replacement, {'execution': replacement, 'identity': 'librarian', 'ephemeral': False})

        await service.tick(self.state, poll=False, reconcile_runtime=False)
        await service.tick(self.state, poll=False, reconcile_runtime=False)

        by_subscription = {row['subscription']: row for row in self.deliveries()}
        self.assertEqual(by_subscription['watch.acked']['replay'], 0)
        self.assertEqual(by_subscription['watch.pending']['replay'], 1)
        self.assertEqual(by_subscription['watch.pending']['ack_execution'], replacement)
        self.assertEqual(len(self.requests(old)), 2)
        self.assertEqual(len(self.requests(replacement)), 1)
        self.assertTrue(next(iter(self.requests(replacement))).startswith('delivery_'))
        self.assertIn(':replay:1', next(iter(self.requests(replacement))))

    async def test_another_agent_cannot_ack_a_delivery(self):
        librarian = self.identity('librarian')
        planner = self.identity('planner')
        self.subscribe('watch', 'librarian')

        self.publish()
        await service.tick(self.state, poll=False, reconcile_runtime=False)
        delivery = self.deliveries()[0]

        with self.assertRaisesRegex(ValueError, 'belongs to another agent'):
            await service.tool(self.state, self.actor(planner), 'ack_event',
                               {'delivery_id': delivery['id']})
        self.assertIsNone(self.deliveries()[0]['acked_at'])


if __name__ == '__main__':
    unittest.main()
