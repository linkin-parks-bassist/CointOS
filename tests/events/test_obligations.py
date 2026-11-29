import builtins
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from agent_events import obligations, service, storage


class ObligationsStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _bundle(self, identity='alice', obligations_list=None, task_watches=None, followups=None):
        bundle = {'identity': {'id': identity}}
        if obligations_list is not None:
            bundle['obligations'] = obligations_list
        if task_watches is not None:
            bundle['task_watches'] = task_watches
        if followups is not None:
            bundle['followups'] = followups
        return bundle

    def test_import_list_owned_and_finish_lifecycle(self):
        with storage.transaction(self.root) as db:
            res_a = obligations.import_work(db, self._bundle(
                identity='alice',
                obligations_list=[
                    {'id': 'obl_1', 'title': 'Send weekly summary'},
                    {'id': 'obl_2', 'title': 'Review PR'},
                ],
            ))
            obligations.import_work(db, self._bundle(
                identity='bob',
                obligations_list=[{'id': 'obl_bob', 'title': 'Bob task'}],
            ))

        self.assertEqual(res_a['identity'], 'alice')
        self.assertEqual([o['id'] for o in res_a['obligations']], ['obl_1', 'obl_2'])
        self.assertEqual([o['id'] for o in obligations.list_owned(self.root, 'alice')], ['obl_1', 'obl_2'])
        self.assertEqual([o['id'] for o in obligations.list_owned(self.root, 'bob')], ['obl_bob'])

        finished = obligations.finish(self.root, 'alice', 'obl_1')
        self.assertEqual(finished['state'], 'finished')
        self.assertIsInstance(finished['finished_at'], float)

        # Idempotent finish preserves original finished_at.
        finished_again = obligations.finish(self.root, 'alice', 'obl_1')
        self.assertEqual(finished_again, finished)

        # list_owned excludes finished by default and includes when requested.
        self.assertEqual([o['id'] for o in obligations.list_owned(self.root, 'alice')], ['obl_2'])
        self.assertEqual(
            [o['id'] for o in obligations.list_owned(self.root, 'alice', include_finished=True)],
            ['obl_1', 'obl_2'],
        )

    def test_finish_refuses_other_owners_and_missing(self):
        with storage.transaction(self.root) as db:
            obligations.import_work(db, self._bundle(
                identity='alice',
                obligations_list=[{'id': 'obl_owned', 'title': 'Private'}],
            ))

        with self.assertRaisesRegex(ValueError, 'another identity'):
            obligations.finish(self.root, 'bob', 'obl_owned')

        obligations.finish(self.root, 'alice', 'obl_owned')

        # Still refuses other owner even after already finished.
        with self.assertRaisesRegex(ValueError, 'another identity'):
            obligations.finish(self.root, 'bob', 'obl_owned')

        with self.assertRaises(KeyError):
            obligations.finish(self.root, 'alice', 'obl_missing')

    def test_import_work_replay_ignores_mutable_state_and_rejects_changed_content(self):
        bundle = self._bundle(
            identity='alice',
            obligations_list=[{'id': 'obl_1', 'title': 'Check deployment'}],
            task_watches=[{'id': 'watch_1', 'task': 'job_100', 'reason': 'build'}],
        )
        with storage.transaction(self.root) as db:
            obligations.import_work(db, bundle)

        finished = obligations.finish(self.root, 'alice', 'obl_1')

        # Simulate watch becoming observed in storage.
        with storage.transaction(self.root) as db:
            watch = storage.require(db, 'task_watches', 'watch_1')
            watch.update(state='observed', observed_state='complete', resolved_task='job_100', observed_at=123.0)
            storage.put(db, 'task_watches', 'watch_1', watch)

        # Replay with different mutable state must succeed and preserve durable mutable state.
        replay_bundle = self._bundle(
            identity='alice',
            obligations_list=[{'id': 'obl_1', 'title': 'Check deployment', 'state': 'open'}],
            task_watches=[{'id': 'watch_1', 'task': 'job_100', 'reason': 'build', 'state': 'pending'}],
        )
        with storage.transaction(self.root) as db:
            replayed = obligations.import_work(db, replay_bundle)
            self.assertEqual(replayed['obligations'][0]['state'], 'finished')
            self.assertEqual(replayed['obligations'][0]['finished_at'], finished['finished_at'])
            self.assertEqual(replayed['task_watches'][0]['state'], 'observed')
            self.assertEqual(replayed['task_watches'][0]['observed_at'], 123.0)

        # Changed immutable content on same ID must be rejected via fingerprint check.
        changed_obl = self._bundle(
            identity='alice',
            obligations_list=[{'id': 'obl_1', 'title': 'Tampered title'}],
        )
        with self.assertRaisesRegex(ValueError, 'different content'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, changed_obl)

        changed_watch = self._bundle(
            identity='alice',
            task_watches=[{'id': 'watch_1', 'task': 'job_999', 'reason': 'build'}],
        )
        with self.assertRaisesRegex(ValueError, 'different content'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, changed_watch)

        # Duplicate ID with different content within the same bundle must fail.
        dup_bundle = self._bundle(
            identity='alice',
            obligations_list=[
                {'id': 'obl_dup', 'title': 'First'},
                {'id': 'obl_dup', 'title': 'Second'},
            ],
        )
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, dup_bundle)

        # Cross-identity ID reuse must fail.
        other_owner = self._bundle(
            identity='bob',
            obligations_list=[{'id': 'obl_1', 'title': 'Check deployment'}],
        )
        with self.assertRaisesRegex(ValueError, 'another identity'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, other_owner)

    def test_followups_become_pending_task_watches_without_reading_legacy_paths(self):
        bundle = self._bundle(
            identity='alice',
            followups=[
                {
                    'id': 'fu_1',
                    'task': 'job_legacy_1',
                    'legacy_path': '/nonexistent/state/coin-alice/followups/followups.json',
                    'state': 'completed',
                },
            ],
        )
        with (
            mock.patch.object(builtins, 'open', side_effect=AssertionError('must not open files')),
            mock.patch.object(os, 'open', side_effect=AssertionError('must not os.open')),
            mock.patch.object(os, 'listdir', side_effect=AssertionError('must not listdir')),
            mock.patch.object(os, 'scandir', side_effect=AssertionError('must not scandir')),
            mock.patch.object(Path, 'read_text', side_effect=AssertionError('must not read_text')),
        ):
            with storage.transaction(self.root) as db:
                res = obligations.import_work(db, bundle)
                stored = storage.require(db, 'task_watches', 'fu_1')

        self.assertEqual(len(res['task_watches']), 1)
        self.assertEqual(stored['identity'], 'alice')
        self.assertEqual(stored['task'], 'job_legacy_1')
        self.assertEqual(stored['state'], 'pending')
        self.assertEqual(stored['source'], 'followup')

    def test_import_rejects_mismatched_item_identity_and_invalid_inputs(self):
        with self.assertRaisesRegex(ValueError, 'another identity'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, self._bundle(
                    identity='alice',
                    obligations_list=[{'id': 'obl_x', 'identity': 'bob'}],
                ))

        with self.assertRaisesRegex(ValueError, 'another identity'):
            with storage.transaction(self.root) as db:
                obligations.import_work(db, self._bundle(
                    identity='alice',
                    task_watches=[{'id': 'w_x', 'task': 't1', 'parent': 'bob'}],
                ))

        with self.assertRaises(ValueError):
            obligations.list_owned(self.root, '')


class ObserveWatchesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(self.tmp.name)
        self.service = {'root': self.root}

    def tearDown(self):
        self.tmp.cleanup()

    async def test_observe_terminal_states_and_exact_once_ordinary_event(self):
        with storage.transaction(self.root) as db:
            storage.put(db, 'streams', 'agent.tasks', {'id': 'agent.tasks'})
            storage.put(db, 'subscriptions', 'tasks.alice', {
                'id': 'tasks.alice',
                'stream': 'agent.tasks',
                'target': 'alice',
                'equals': {'payload.parent': 'alice'},
            })
            obligations.import_work(db, {
                'identity': {'id': 'alice'},
                'task_watches': [
                    {'id': 'w_complete', 'task': 't_complete'},
                    {'id': 'w_failed', 'task': 't_failed'},
                    {'id': 'w_cancelled', 'task': 't_cancelled'},
                    {'id': 'w_deleted', 'task': 't_deleted'},
                ],
            })

        statuses = {
            't_complete': {'state': 'complete', 'summary': 'all green'},
            't_failed': {'state': 'failed', 'summary': 'boom'},
            't_cancelled': {'state': 'cancelled'},
            't_deleted': {'state': 'deleted', 'summary': 'gc'},
        }
        calls = []

        async def lookup(task):
            calls.append(task)
            return statuses[task]

        events = await obligations.observe_watches(self.service, service.publish_tx, lookup)
        self.assertEqual(len(events), 4)
        self.assertEqual(len(calls), 4)

        with storage.transaction(self.root) as db:
            stored_events = storage.events(db, 'agent.tasks')
            deliveries = [dict(row) for row in db.execute('SELECT * FROM deliveries ORDER BY rowid')]
            watches = {w['id']: w for w in storage.objects(db, 'task_watches')}

        self.assertEqual(len(stored_events), 4)
        self.assertEqual(len(deliveries), 4)
        self.assertTrue(all(d['target'] == 'alice' and d['status'] == 'pending' for d in deliveries))

        by_watch = {e['payload']['watch']: e for e in stored_events}
        self.assertEqual(by_watch['w_complete']['type'], 'task.complete')
        self.assertEqual(by_watch['w_complete']['payload'], {
            'parent': 'alice',
            'watch': 'w_complete',
            'task': 't_complete',
            'origin_task': 't_complete',
            'state': 'complete',
            'summary': 'all green',
        })
        self.assertEqual(by_watch['w_cancelled']['type'], 'task.cancelled')
        self.assertNotIn('summary', by_watch['w_cancelled']['payload'])

        for wid, state in (
            ('w_complete', 'complete'),
            ('w_failed', 'failed'),
            ('w_cancelled', 'cancelled'),
            ('w_deleted', 'deleted'),
        ):
            self.assertEqual(watches[wid]['state'], 'observed')
            self.assertEqual(watches[wid]['observed_state'], state)
            self.assertEqual(watches[wid]['event'], by_watch[wid]['id'])

        # Second pass is a no-op (exact-once; observed watches are not re-looked up).
        events_again = await obligations.observe_watches(self.service, service.publish_tx, lookup)
        self.assertEqual(events_again, [])
        self.assertEqual(len(calls), 4)

        # Even if a watch were forcibly reset to pending, stable operation ID keeps event exact-once.
        with storage.transaction(self.root) as db:
            w = storage.require(db, 'task_watches', 'w_complete')
            w['state'] = 'pending'
            storage.put(db, 'task_watches', 'w_complete', w)

        deduped = await obligations.observe_watches(self.service, service.publish_tx, lookup)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]['id'], by_watch['w_complete']['id'])
        with storage.transaction(self.root) as db:
            self.assertEqual(len(storage.events(db, 'agent.tasks')), 4)

    async def test_retains_nonterminal_until_terminal(self):
        with storage.transaction(self.root) as db:
            obligations.import_work(db, {
                'identity': {'id': 'alice'},
                'task_watches': [{'id': 'w_live', 'task': 't_live'}],
            })

        current_state = {'state': 'running'}

        async def lookup(task):
            return dict(current_state)

        for nonterminal in ('running', 'queued', 'pending', 'idle', 'paused', 'exhausted'):
            current_state = {'state': nonterminal}
            events = await obligations.observe_watches(self.service, service.publish_tx, lookup)
            self.assertEqual(events, [])
            with storage.transaction(self.root) as db:
                self.assertEqual(storage.require(db, 'task_watches', 'w_live')['state'], 'pending')
                self.assertEqual(storage.events(db, 'agent.tasks'), [])

        current_state = {'state': 'complete', 'summary': 'done'}
        events = await obligations.observe_watches(self.service, service.publish_tx, lookup)
        self.assertEqual(len(events), 1)
        with storage.transaction(self.root) as db:
            self.assertEqual(storage.require(db, 'task_watches', 'w_live')['state'], 'observed')
            self.assertEqual(len(storage.events(db, 'agent.tasks')), 1)

    async def test_follows_successor_links_to_terminal_and_nonterminal(self):
        with storage.transaction(self.root) as db:
            obligations.import_work(db, {
                'identity': {'id': 'alice'},
                'task_watches': [
                    {'id': 'w_chain_done', 'task': 't1'},
                    {'id': 'w_chain_live', 'task': 'u1'},
                ],
            })

        graph = {
            't1': {'state': 'exhausted', 'successor': 't2'},
            't2': {'state': 'exhausted', 'successor': 't3'},
            't3': {'state': 'complete', 'summary': 'finished in t3'},
            'u1': {'state': 'exhausted', 'successor': 'u2'},
            'u2': {'state': 'running'},
        }

        async def lookup(task):
            return graph[task]

        events = await obligations.observe_watches(self.service, service.publish_tx, lookup)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['payload'], {
            'parent': 'alice',
            'watch': 'w_chain_done',
            'task': 't3',
            'origin_task': 't1',
            'state': 'complete',
            'summary': 'finished in t3',
        })
        with storage.transaction(self.root) as db:
            done_watch = storage.require(db, 'task_watches', 'w_chain_done')
            live_watch = storage.require(db, 'task_watches', 'w_chain_live')
        self.assertEqual(done_watch['state'], 'observed')
        self.assertEqual(done_watch['resolved_task'], 't3')
        self.assertEqual(live_watch['state'], 'pending')

    async def test_cycles_and_hop_bound_fail_closed(self):
        with storage.transaction(self.root) as db:
            obligations.import_work(db, {
                'identity': {'id': 'alice'},
                'task_watches': [{'id': 'w_cycle', 'task': 'c1'}],
            })

        cyclic_graph = {
            'c1': {'state': 'exhausted', 'successor': 'c2'},
            'c2': {'state': 'exhausted', 'successor': 'c1'},
        }

        async def lookup_cycle(task):
            return cyclic_graph[task]

        with self.assertRaisesRegex(ValueError, 'cyclic'):
            await obligations.observe_watches(self.service, service.publish_tx, lookup_cycle)

        with storage.transaction(self.root) as db:
            self.assertEqual(storage.require(db, 'task_watches', 'w_cycle')['state'], 'pending')
            self.assertEqual(storage.events(db, 'agent.tasks'), [])

        # Long chain exceeding bounded visited set fails closed.
        async def lookup_long(task):
            idx = int(task.removeprefix('c'))
            return {'state': 'exhausted', 'successor': f'c{idx + 1}'}

        with self.assertRaisesRegex(ValueError, 'exceeded limit'):
            await obligations.observe_watches(
                self.service, service.publish_tx, lookup_long, max_hops=4
            )

        with storage.transaction(self.root) as db:
            self.assertEqual(storage.require(db, 'task_watches', 'w_cycle')['state'], 'pending')
            self.assertEqual(storage.events(db, 'agent.tasks'), [])


if __name__ == '__main__':
    unittest.main()
