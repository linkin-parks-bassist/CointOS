import os
import tempfile
import unittest
from pathlib import Path

from cointos_scheduler import retention, store


class PruneTerminalWorkspacesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        store.initialize(self.root)
        self.instances = self.root / 'instances'
        self.instances.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def instance(self, ident, state, **extra):
        directory = self.instances / ident
        (directory / 'tmp' / 'opencode').mkdir(parents=True)
        (directory / 'tmp' / 'opencode' / 'scratch.bin').write_bytes(b'x' * 4096)
        (directory / 'cache' / 'tool').mkdir(parents=True)
        (directory / 'cache' / 'tool' / 'blob').write_bytes(b'y' * 4096)
        (directory / 'data').mkdir()
        (directory / 'data' / 'session.db').write_bytes(b'z' * 1024)
        (directory / 'transcript.json').write_text('{"turns": []}')
        with store.transaction(self.root) as db:
            store.put(db, 'instances', ident, {'id': ident, 'state': state, 'created_at': 1.0, **extra})
        old = 1000.0
        for path in [directory, *directory.rglob('*')]:
            os.utime(path, (old, old))
        return directory

    def prune(self, **kwargs):
        return retention.prune_terminal_workspaces(self.root, now=10_000.0, **kwargs)

    def test_terminal_scratch_is_removed_and_records_survive(self):
        directory = self.instance('done', 'complete')
        summary = self.prune()
        self.assertEqual([item['id'] for item in summary['pruned']], ['done'])
        self.assertEqual(sorted(summary['pruned'][0]['subtrees']), ['cache', 'tmp'])
        self.assertFalse((directory / 'tmp').exists())
        self.assertFalse((directory / 'cache').exists())
        self.assertTrue((directory / 'transcript.json').is_file())
        self.assertTrue((directory / 'data' / 'session.db').is_file())
        self.assertGreater(summary['bytes'], 0)
        with store.transaction(self.root) as db:
            self.assertEqual(store.require(db, 'instances', 'done')['state'], 'complete')

    def test_live_instance_keeps_its_workspace(self):
        directory = self.instance('live', 'idle')
        summary = self.prune()
        self.assertEqual(summary['pruned'], [])
        self.assertTrue((directory / 'tmp' / 'opencode' / 'scratch.bin').is_file())
        self.assertTrue((directory / 'cache' / 'tool' / 'blob').is_file())

    def test_recent_terminal_instance_is_skipped_until_grace_expires(self):
        directory = self.instance('fresh', 'stopped')
        summary = self.prune(grace_seconds=100_000.0)
        self.assertEqual(summary['pruned'], [])
        self.assertIn('fresh', summary['skipped'])
        self.assertTrue((directory / 'tmp').is_dir())

    def test_worker_holding_owner_lock_is_never_pruned(self):
        directory = self.instance('busy', 'stopped')
        handle = (directory / 'owner.lock').open('a+')
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            summary = self.prune()
            self.assertEqual(summary['pruned'], [])
            self.assertIn('busy', summary['skipped'])
            self.assertTrue((directory / 'tmp').is_dir())
        finally:
            handle.close()

    def test_stale_worker_pid_does_not_block_pruning(self):
        directory = self.instance('stale', 'complete', pid=424242)
        summary = self.prune()
        self.assertEqual([item['id'] for item in summary['pruned']], ['stale'])
        self.assertFalse((directory / 'tmp').exists())

    def test_exhausted_instance_is_pruned_but_inference_blocked_is_not(self):
        done = self.instance('exhausted', 'idle', exhausted=True)
        held = self.instance('blocked', 'failed', inference_blocked=True)
        summary = self.prune()
        self.assertEqual([item['id'] for item in summary['pruned']], ['exhausted'])
        self.assertFalse((done / 'tmp').exists())
        self.assertTrue((held / 'tmp').is_dir())

    def test_dry_run_reports_without_removing(self):
        directory = self.instance('dry', 'deleted')
        summary = self.prune(apply=False)
        self.assertEqual([item['id'] for item in summary['pruned']], ['dry'])
        self.assertGreater(summary['bytes'], 0)
        self.assertTrue((directory / 'tmp').is_dir())

    def test_second_run_has_nothing_left_to_prune(self):
        self.instance('once', 'complete')
        self.prune()
        self.assertEqual(self.prune()['pruned'], [])

    def test_clean_workspace_needs_no_lock_probe(self):
        from unittest.mock import patch
        self.instance('clean', 'complete')
        self.prune()
        with patch.object(retention, '_busy') as busy:
            self.prune()
        busy.assert_not_called()

    def test_disappearing_scratch_does_not_abort_sweep(self):
        from unittest.mock import patch
        directory = self.instance('race', 'complete')
        size = retention._size

        def concurrent_expiry(path):
            if path == directory / 'tmp':
                raise FileNotFoundError
            return size(path)

        with patch.object(retention, '_size', concurrent_expiry):
            result = self.prune()
        self.assertIn('race', result['skipped'])
        self.assertFalse((directory / 'cache').exists())
        self.assertTrue((directory / 'data').exists())

    def test_missing_instance_directory_is_tolerated(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'gone', {'id': 'gone', 'state': 'deleted', 'created_at': 1.0})
        self.assertEqual(self.prune()['pruned'], [])

    def test_expiry_covers_inference_keyed_metrics_and_chunk_events_before_deleting_mapping(self):
        self.instance('old', 'complete', lifetime='job')
        with store.transaction(self.root) as db:
            store.put(db, 'inference', 'inf_old', {'id': 'inf_old', 'instance': 'old', 'state': 'complete'})
            store.put(db, 'inference', 'inf_keep', {'id': 'inf_keep', 'instance': 'keep', 'state': 'complete'})
            store.put(db, 'metrics', 'inf_old', {'id': 'inf_old', 'instance': 'old', 'state': 'complete'})
            store.put(db, 'metrics', 'orphan_metric', {'id': 'orphan_metric', 'instance': 'old', 'state': 'complete'})
            store.put(db, 'metrics', 'inf_keep', {'id': 'inf_keep', 'instance': 'keep', 'state': 'complete'})
            store.put(db, 'instances', 'keep', {'id': 'keep', 'state': 'complete', 'lifetime': 'job'})
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inf_old', 'chunk', '{}', 1.0))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('old', 'chunk', '{}', 1.0))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inf_keep', 'chunk', '{}', 1.0))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('keep', 'chunk', '{}', 1.0))
        self.assertEqual(retention.purge(self.root, ['old']), ['old'])
        with store.connect(self.root) as db:
            self.assertIsNone(store.get(db, 'inference', 'inf_old'))
            self.assertIsNotNone(store.get(db, 'inference', 'inf_keep'))
            self.assertIsNone(store.get(db, 'metrics', 'inf_old'))
            self.assertIsNone(store.get(db, 'metrics', 'orphan_metric'))
            self.assertIsNotNone(store.get(db, 'metrics', 'inf_keep'))
            self.assertEqual([row[0] for row in db.execute('SELECT owner FROM events ORDER BY owner')],
                             ['inf_keep', 'keep'])

    def test_active_instance_metadata_and_events_owner_kind_seq_avoid_temp_btree_and_full_scans(self):
        with store.transaction(self.root) as db:
            for i in range(5):
                store.put(db, 'instances', f'done_{i}', {'id': f'done_{i}', 'state': 'complete', 'history': {'big': 'x' * 500}})
            store.put(db, 'instances', 'del_1', {'id': 'del_1', 'state': 'deleted'})
            store.put(db, 'instances', 'fail_1', {'id': 'fail_1', 'state': 'failed'})
            store.put(db, 'instances', 'live_1', {'id': 'live_1', 'state': 'running'})
            store.put(db, 'instances', 'paused_1', {'id': 'paused_1', 'state': 'paused'})
            store.put(db, 'instances', 'retiring_1', {'id': 'retiring_1', 'state': 'complete', 'retire_pending': 'gen1'})

        with store.connect(self.root) as db:
            active_ids = {item['id'] for item in store.active_instance_metadata(db)}
            self.assertEqual(active_ids, {'live_1', 'paused_1', 'retiring_1'})
            plan_active = ' '.join(row[3] for row in db.execute(
                "EXPLAIN QUERY PLAN " + store.ACTIVE_INSTANCE_SQL))
            self.assertIn('instances_active_maintenance_v3', plan_active)
            self.assertNotIn('TEMP B-TREE', plan_active)

            plan_all = ' '.join(
                row[3] for row in db.execute(
                    "EXPLAIN QUERY PLAN SELECT json_remove(body, '$.history') FROM records WHERE kind='instances'"
                )
            )
            self.assertNotIn('TEMP B-TREE', plan_all)

            plan_sidecar = ' '.join(
                row[3] for row in db.execute(
                    "EXPLAIN QUERY PLAN SELECT at FROM events "
                    "WHERE owner=? AND kind='output' AND +at>=? ORDER BY seq DESC LIMIT 4000",
                    ('live_1', 0.0),
                )
            )
            self.assertIn('events_owner_kind_seq', plan_sidecar)
            self.assertNotIn('TEMP B-TREE', plan_sidecar)

    def test_prune_scheduler_db_reclaims_aged_disposable_rows_preserving_live_and_lifecycle(self):
        now = 200000.0
        with store.transaction(self.root) as db:
            # Aged vs fresh events
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('a', 'chunk', '{}', now - 7200))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('a', 'chunk', '{}', now - 60))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('a', 'output', '{}', now - 90000))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('a', 'output', '{}', now - 60))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('a', 'request.complete', '{}', now - 90000))
            # Aged completed vs active inference
            store.put(db, 'inference', 'inf_old', {'id': 'inf_old', 'state': 'complete', 'completed_at': now - 90000})
            store.put(db, 'inference', 'inf_new', {'id': 'inf_new', 'state': 'complete', 'completed_at': now - 60})
            store.put(db, 'inference', 'inf_run', {'id': 'inf_run', 'state': 'running', 'started_at': now - 90000})
            # Excess native_events
            for i in range(5):
                store.put(db, 'native_events', f'evt_{i:04d}', {'seen': True})
            # Protected live/fresh records, plus an unreachable orphaned transcript cache
            store.put(db, 'instances', 'inst_1', {'id': 'inst_1', 'state': 'complete', 'created_at': now - 60})
            store.put(db, 'instances', 'live_1', {'id': 'live_1', 'state': 'running', 'history': [{'role': 'user'}]})
            store.put(db, 'requests', 'req_1', {
                'id': 'req_1', 'instance': 'inst_1', 'state': 'complete',
                'completed_at': now - 60, 'context': {'keep': True},
            })
            store.put(db, 'transcripts', 'inst_1', {'id': 'inst_1', 'messages': []})
            store.put(db, 'transcripts', 'tr_1', {'id': 'tr_1', 'messages': []})

        summary = retention.prune_scheduler_db(self.root, now=now, max_native_events=2)
        self.assertEqual(summary, {
            'chunks': 1, 'outputs': 1, 'inference': 1, 'requests_scrubbed': 0,
            'instances_scrubbed': 0, 'transcripts': 1, 'native_events': 3,
        })
        with store.connect(self.root) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='chunk'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='output'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='request.complete'").fetchone()[0], 1)
            self.assertIsNone(store.get(db, 'inference', 'inf_old'))
            self.assertIsNotNone(store.get(db, 'inference', 'inf_new'))
            self.assertIsNotNone(store.get(db, 'inference', 'inf_run'))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM records WHERE kind='native_events'").fetchone()[0], 2)
            self.assertIsNotNone(store.get(db, 'instances', 'inst_1'))
            self.assertEqual(store.require(db, 'instances', 'live_1')['history'], [{'role': 'user'}])
            self.assertEqual(store.require(db, 'requests', 'req_1')['context'], {'keep': True})
            self.assertIsNotNone(store.get(db, 'transcripts', 'inst_1'))
            self.assertIsNone(store.get(db, 'transcripts', 'tr_1'))


if __name__ == '__main__':
    unittest.main()
