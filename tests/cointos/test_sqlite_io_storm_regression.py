import contextlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos import execution, service, storage as dbs


class SqliteIoStormRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_partial_indexes_are_selected_by_query_planner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            with contextlib.closing(dbs.connect(root)) as db:
                checks = (
                    (
                        'idx_ephemera_creating_v2',
                        "SELECT id FROM objects WHERE kind='ephemera' "
                        "AND json_extract(body, '$.admission')='creating'",
                    ),
                    (
                        'idx_ephemera_uninit_v2',
                        "SELECT body FROM objects WHERE kind='ephemera' "
                        "AND COALESCE(json_extract(body, '$.lifecycle_initialized'), 0) = 0",
                    ),
                    (
                        'idx_ephemera_external_ppid',
                        "SELECT id FROM objects WHERE kind='ephemera' "
                        "AND json_extract(body, '$.driver')='external' "
                        "AND json_extract(body, '$.ppid')=1234",
                    ),
                    (
                        'idx_subs_interactive_v2',
                        "SELECT body FROM objects WHERE kind='subscriptions' "
                        "AND json_extract(body, '$.target')='__interactive__'",
                    ),
                    (
                        'idx_control_intents_pending',
                        "SELECT body FROM objects WHERE kind='control_intents' "
                        "AND json_extract(body, '$.state')='pending'",
                    ),
                )
                for expected_index, sql in checks:
                    plan = ' '.join(
                        str(row['detail'])
                        for row in db.execute('EXPLAIN QUERY PLAN ' + sql).fetchall()
                    )
                    self.assertIn(expected_index, plan, f'{sql} plan was: {plan}')

    def test_record_observation_is_read_only_when_backend_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            with dbs.transaction(root) as db:
                dbs.put(db, 'ephemera', 'exec-1', {'id': 'exec-1', 'backend': 'local'})
            svc = {'root': root}
            observed = {
                'instance': {'id': 'exec-1', 'backend': 'local', 'backend_location': 'local', 'provider': 'local'},
                'phase': 'idle',
                'revision': 5,
                'requests': [],
            }
            with patch.object(dbs, 'transaction', side_effect=AssertionError('unexpected write transaction')):
                self.assertEqual(execution.record_observation(svc, 'exec-1', observed), observed)

    async def test_reconcile_controls_refuses_external_ephemera_and_backs_off_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            svc = {'root': root}
            with dbs.transaction(root) as db:
                dbs.put(db, 'ephemera', 'ext-1', {
                    'id': 'ext-1', 'driver': 'external', 'parent': '__interactive__', 'state': 'active',
                })
                execution.stage_control(db, svc, 'ext-1', 'pause', 'op-ext', '__interactive__')
                execution.stage_control(db, svc, 'missing-1', 'pause', 'op-miss', 'alice')

            calls = []

            async def failing_api(_svc, path, body=None):
                calls.append(path)
                raise ValueError('HTTP 400: instances missing-1 not found')

            await execution.reconcile_controls(svc, failing_api, respect_backoff=True)
            with contextlib.closing(dbs.connect(root)) as db:
                ext_intent = dbs.require(db, 'control_intents', 'op-ext')
                miss_intent = dbs.require(db, 'control_intents', 'op-miss')
            self.assertEqual(ext_intent['state'], 'refused')
            self.assertIn('external', ext_intent['error'])
            self.assertEqual(miss_intent['state'], 'pending')
            self.assertEqual(calls, ['instances/missing-1/control'])

            # Immediate second reconcile with respect_backoff=True skips backed-off intent.
            await execution.reconcile_controls(svc, failing_api, respect_backoff=True)
            self.assertEqual(calls, ['instances/missing-1/control'])

            # Even without backoff, repeating the exact same error within 60s avoids redundant DB writes.
            tx_calls = 0
            real_tx = dbs.transaction

            def counting_tx(*args, **kwargs):
                nonlocal tx_calls
                tx_calls += 1
                return real_tx(*args, **kwargs)

            with patch.object(dbs, 'transaction', side_effect=counting_tx):
                await execution.reconcile_controls(svc, failing_api, respect_backoff=False)
            self.assertEqual(tx_calls, 0)

    async def test_held_deliveries_skip_noop_db_writes_and_align_60s_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {'poll_seconds': 2.0}}
            subscriptions = {'sub-held': {'id': 'sub-held', 'stream': 'timer', 'execution': 'stopped-job'}}
            with dbs.transaction(root) as db:
                for idx in range(5):
                    db.execute(
                        'INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',
                        (f'd{idx}', f'e{idx}', '__interactive__', 'sub-held', 'pending', None, None),
                    )

            async def held_deliver(_svc, _row):
                raise service.DeliveryHeld('job is explicitly stopped; delivery retained')

            with contextlib.closing(dbs.connect(root)) as db:
                rows = [dict(r) for r in db.execute('SELECT * FROM deliveries ORDER BY id')]

            # First pass records the error once per delivery.
            with patch.object(service, 'deliver', held_deliver):
                await service._deliver_batch(state, rows, subscriptions, respect_backoff=False)

            deadlines = {entry['next_at'] for entry in state['delivery_backoff'].values()}
            self.assertEqual(len(deadlines), 1)

            # Subsequent identical held retries must not open any SQLite write transactions.
            with patch.object(service, 'deliver', held_deliver), \
                 patch.object(dbs, 'transaction', side_effect=AssertionError('unexpected noop write')):
                for _ in range(7):
                    await service._deliver_batch(state, rows, subscriptions, respect_backoff=False)

            # Backoff cap for DeliveryHeld grows to 60s rather than spinning at 5s.
            now = time.monotonic()
            for entry in state['delivery_backoff'].values():
                self.assertGreater(entry['next_at'] - now, 50.0)

    def test_pending_deliveries_only_loads_referenced_subscriptions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            with dbs.transaction(root) as db:
                dbs.put(db, 'subscriptions', 'used-sub', {'id': 'used-sub', 'stream': 's', 'target': 'alice'})
                dbs.put(db, 'subscriptions', 'unused-sub', {'id': 'unused-sub', 'stream': 's', 'target': 'bob'})
            with contextlib.closing(dbs.connect(root)) as db:
                rows, subs = service._pending_deliveries(db)
            self.assertEqual((rows, subs), ([], {}))

            with dbs.transaction(root) as db:
                db.execute(
                    'INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',
                    ('d1', 'e1', 'alice', 'used-sub', 'pending', None, None),
                )
            with contextlib.closing(dbs.connect(root)) as db:
                rows, subs = service._pending_deliveries(db)
            self.assertEqual(len(rows), 1)
            self.assertEqual(list(subs.keys()), ['used-sub'])

    async def test_control_ephemeral_rejects_external_session_without_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            svc = {'root': root, 'config': {}, 'token': 'tok', 'url': 'http://127.0.0.1:4222'}
            with dbs.transaction(root) as db:
                dbs.put(db, 'ephemera', 'codex_interactive_caller', {
                    'id': 'codex_interactive_caller', 'driver': 'external',
                    'parent': '__interactive__', 'state': 'active', 'name': 'Caller',
                })
                dbs.put(db, 'ephemera', 'codex_interactive_abc', {
                    'id': 'codex_interactive_abc', 'driver': 'external',
                    'parent': '__interactive__', 'state': 'active', 'name': 'ExtAgent',
                })
            interactive_actor = {
                'identity': '__interactive__', 'execution': 'codex_interactive_caller',
                'ephemeral': True, 'external': True,
            }
            with self.assertRaisesRegex(ValueError, 'external interactive sessions'):
                await service.tool(svc, interactive_actor, 'control_ephemeral', {
                    'id': 'codex_interactive_abc', 'action': 'pause', 'operation': 'op-ext-reject',
                })
            with contextlib.closing(dbs.connect(root)) as db:
                self.assertIsNone(dbs.get(db, 'control_intents', 'op-ext-reject'))


if __name__ == '__main__':
    unittest.main()
