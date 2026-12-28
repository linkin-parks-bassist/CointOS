"""Verify scheduler DB pruning, incremental metrics cache, and event-driven pool wakes."""
import asyncio
import contextlib
import tempfile
import time
import unittest
from pathlib import Path

from cointos_scheduler import metrics, retention, service, store, worker


class SchedulerPruningAndAsyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = store.initialize(Path(self.tmp.name) / 'state')

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_expiry_skips_anchor_scan_and_writer(self):
        from unittest.mock import patch
        with patch.object(retention, '_anchors') as anchors, patch.object(store, 'transaction') as writer:
            retention.prune_scheduler_db(self.root)
        anchors.assert_not_called()
        writer.assert_not_called()

    def test_unchanged_stream_policy_does_not_append_wal(self):
        with contextlib.closing(store.connect(self.root)) as db:
            db.execute('CREATE TRIGGER suppress_stream_log BEFORE INSERT ON events BEGIN SELECT 1; END')
            store.configure_stream_log(db, False)
            db.commit()
            wal = self.root / 'state.sqlite3-wal'
            size = wal.stat().st_size
            self.assertGreater(size, 0)
            store.configure_stream_log(db, False)
            db.commit()
            self.assertEqual(wal.stat().st_size, size)
            self.assertIn('RAISE(IGNORE)', db.execute(
                "SELECT sql FROM sqlite_master WHERE name='suppress_stream_log'").fetchone()[0])

    def test_anchor_bound_after_retention_read_preserves_its_context(self):
        from unittest.mock import patch
        transaction = store.transaction
        with transaction(self.root) as db:
            store.put(db, 'requests', 'anchor', {'id': 'anchor', 'state': 'complete',
                      'instance': 'agent', 'completed_at': 1, 'context': {'version': 1}})

        @contextlib.contextmanager
        def bind_before_apply(root):
            with transaction(root) as db:
                store.put(db, 'context_episodes', 'agent', {'request': 'anchor'})
            with transaction(root) as db:
                yield db

        with patch.object(store, 'transaction', bind_before_apply):
            result = retention.prune_scheduler_db(self.root)
        self.assertEqual(result['requests_scrubbed'], 0)
        with contextlib.closing(store.reader(self.root)) as db:
            self.assertIn('context', store.require(db, 'requests', 'anchor'))

    def test_retention_uses_expiry_indexes(self):
        from unittest.mock import patch
        queries = []
        reader = store.reader(self.root)
        reader.set_trace_callback(queries.append)
        with patch.object(store, 'reader', return_value=reader):
            retention.prune_scheduler_db(self.root, apply=False)
        with contextlib.closing(store.reader(self.root)) as db:
            plans = [row[3] for sql in queries if sql.startswith('SELECT id FROM records')
                     for row in db.execute('EXPLAIN QUERY PLAN ' + sql)]
        for index in ('request_context_expiry', 'inference_expiry'):
            self.assertTrue(any(index in plan for plan in plans), plans)
        self.assertFalse(any('TEMP B-TREE' in plan for plan in plans), plans)

    def test_prune_scheduler_db_reclaims_aged_bloat_and_preserves_anchors(self):
        now = 1_700_100_000.0
        old = now - 100_000.0
        recent = now - 60.0

        with store.transaction(self.root) as db:
            # Aged and recent chunk/output events
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inf1', 'chunk', '{"chunk":"old"}', old))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inf2', 'chunk', '{"chunk":"new"}', recent))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inst1', 'output', '{"output":{}}', old))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inst1', 'output', '{"output":{}}', recent))
            db.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)", ('inst1', 'request.complete', '{}', old))

            # Completed/failed aged inference vs running/recent inference
            store.put(db, 'inference', 'inf_old', {'id': 'inf_old', 'state': 'complete', 'completed_at': old, 'native': {'big': 1}})
            store.put(db, 'inference', 'inf_new', {'id': 'inf_new', 'state': 'complete', 'completed_at': recent})
            store.put(db, 'inference', 'inf_run', {'id': 'inf_run', 'state': 'running', 'started_at': old})

            # Requests: one anchored by context_episodes, one aged unanchored complete, one queued
            store.put(db, 'context_episodes', 'inst1', {'request': 'req_anchor', 'active_request': 'req_anchor'})
            store.put(db, 'requests', 'req_anchor', {
                'id': 'req_anchor', 'instance': 'inst1', 'state': 'complete', 'completed_at': old,
                'context': {'version': 1, 'instructions': 'keep me'},
            })
            store.put(db, 'requests', 'req_old', {
                'id': 'req_old', 'instance': 'inst1', 'state': 'complete', 'completed_at': old,
                'context': {'version': 1, 'instructions': 'scrub me'}, 'history': ['x'],
            })
            store.put(db, 'requests', 'req_queued', {
                'id': 'req_queued', 'instance': 'inst1', 'state': 'queued', 'created_at': old,
                'context': {'version': 1, 'instructions': 'still queued'},
            })

            # Instances: imported history should be scrubbed; unimported active history kept
            store.put(db, 'instances', 'inst_imported', {
                'id': 'inst_imported', 'state': 'idle', 'history_imported': 'abc', 'history': [{'role': 'user', 'content': 'old'}],
            })
            store.put(db, 'instances', 'inst_pending', {
                'id': 'inst_pending', 'state': 'idle', 'history': [{'role': 'user', 'content': 'seed'}],
            })
            store.put(db, 'instances', 'inst_deleted', {
                'id': 'inst_deleted', 'state': 'deleted', 'created_at': old,
            })

            # Transcripts: deleted instance pruned; active instance preserved
            store.put(db, 'transcripts', 'inst_deleted', {'format': 'json', 'data': {'huge': True}})
            store.put(db, 'transcripts', 'inst_imported', {'format': 'json', 'data': {'live': True}})

            # Legacy native_events dedup keys
            store.put(db, 'native_events', 'ev_1', {'seen': True})
            store.put(db, 'native_events', 'ev_2', {'seen': True})

        summary = retention.prune_scheduler_db(self.root, now=now)
        self.assertEqual(summary['chunks'], 1)
        self.assertEqual(summary['outputs'], 1)
        self.assertEqual(summary['inference'], 1)
        self.assertEqual(summary['requests_scrubbed'], 1)
        self.assertEqual(summary['instances_scrubbed'], 1)
        self.assertEqual(summary['transcripts'], 1)
        self.assertEqual(summary['native_events'], 2)

        with contextlib.closing(store.connect(self.root)) as db:
            # Lifecycle events preserved
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='request.complete'").fetchone()[0], 1)
            # Recent chunk/output preserved
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='chunk'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='output'").fetchone()[0], 1)
            # Active/recent inference preserved; aged completed deleted
            self.assertIsNone(store.get(db, 'inference', 'inf_old'))
            self.assertIsNotNone(store.get(db, 'inference', 'inf_new'))
            self.assertIsNotNone(store.get(db, 'inference', 'inf_run'))
            # Anchored and queued requests keep context; unanchored aged complete request scrubbed
            self.assertIn('context', store.require(db, 'requests', 'req_anchor'))
            self.assertIn('context', store.require(db, 'requests', 'req_queued'))
            scrubbed = store.require(db, 'requests', 'req_old')
            self.assertNotIn('context', scrubbed)
            self.assertNotIn('history', scrubbed)
            # Imported history scrubbed; pending history preserved
            self.assertNotIn('history', store.require(db, 'instances', 'inst_imported'))
            self.assertIn('history', store.require(db, 'instances', 'inst_pending'))
            # Deleted transcript removed; active transcript preserved
            self.assertIsNone(store.get(db, 'transcripts', 'inst_deleted'))
            self.assertIsNotNone(store.get(db, 'transcripts', 'inst_imported'))

    def test_metrics_snapshot_incremental_cache_tracks_appends_and_deletes(self):
        with store.transaction(self.root) as db:
            store.put(db, 'metrics', 'm1', {'instance': 'a', 'state': 'complete', 'wall_seconds': 1.0, 'recorded_at': 1.0})
        first = metrics.snapshot(self.root)
        self.assertEqual(first['totals']['requests'], 1)

        # Unchanged read hits cache cleanly
        second = metrics.snapshot(self.root)
        self.assertEqual(second['totals']['requests'], 1)

        # Append updates incrementally
        with store.transaction(self.root) as db:
            store.put(db, 'metrics', 'm2', {'instance': 'a', 'state': 'complete', 'wall_seconds': 3.0, 'recorded_at': 2.0})
        third = metrics.snapshot(self.root)
        self.assertEqual(third['totals']['requests'], 2)
        self.assertAlmostEqual(third['totals']['wall_seconds_avg'], 2.0)

        # Deletion triggers full refresh cleanly
        with store.transaction(self.root) as db:
            db.execute("DELETE FROM records WHERE kind='metrics' AND id='m1'")
        fourth = metrics.snapshot(self.root)
        self.assertEqual(fourth['totals']['requests'], 1)
        self.assertAlmostEqual(fourth['totals']['wall_seconds_avg'], 3.0)

    def test_native_event_dedup_stays_in_memory(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'i1', {'id': 'i1', 'session': 'ses_1', 'state': 'idle', 'backend': 'b1'})
        ev = {'id': 'evt_mem_1', 'type': 'session.text.delta', 'data': {'sessionID': 'ses_1'}}
        self.assertEqual(worker.apply_native_event(self.root, 'i1', 'ses_1', ev), 'ok')
        self.assertEqual(worker.apply_native_event(self.root, 'i1', 'ses_1', ev), 'ok')
        with contextlib.closing(store.connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM records WHERE kind='native_events'").fetchone()[0], 0)
            # Duplicate was skipped, so only 1 output event emitted
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='output'").fetchone()[0], 1)

    def test_dispatch_pool_wakes_immediately_with_poll_seconds_999(self):
        async def run():
            svc = {
                'root': self.root,
                'config': {'poll_seconds': 999.0, 'slice_seconds': 1.0, 'max_concurrent_local': 4, 'backends': {}},
                'pools': {'p1': {}},
                'admission_pools': {},
                'backend_locks': {},
                'closing': False,
            }
            with store.transaction(self.root) as db:
                store.put(db, 'instances', 'i1', {'id': 'i1', 'state': 'idle', 'priority': 1})

            task = asyncio.create_task(service.dispatch_pool(svc, 'p1'))
            await asyncio.sleep(0.01)  # Let dispatch_pool park on wake.wait()

            ran = asyncio.Event()
            fut = asyncio.get_running_loop().create_future()

            async def fake_forward(backend, body, emit):
                ran.set()

            orig_forward = service.model.forward
            service.model.forward = fake_forward
            try:
                svc['pools']['p1']['job1'] = {
                    'id': 'job1', 'owner': 'i1', 'backend': {'mode': 'request', 'location': 'hosted'},
                    'body': {}, 'future': fut, 'emit': lambda _: None, 'yield_check': lambda: [], 'native': None,
                    'priority': 1,
                }
                service._notify_pool(svc, 'p1')
                await asyncio.wait_for(fut, timeout=0.5)
                self.assertTrue(ran.is_set())
            finally:
                service.model.forward = orig_forward
                svc['closing'] = True
                service._notify_pool(svc, 'p1')
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        asyncio.run(run())
