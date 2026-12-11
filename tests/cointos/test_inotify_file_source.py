"""Verify Linux inotify FileWatcher and upper-layer ephemera/probe pruning."""
import contextlib
import select
import tempfile
import time
import unittest
from pathlib import Path

from cointos import retention, sources, storage as dbs


class InotifyAndPruningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_file_watcher_wakes_on_create_modify_delete_and_skips_forbidden(self):
        watch_dir = self.base / 'watched'
        watch_dir.mkdir()
        secret_dir = watch_dir / 'forbidden'
        secret_dir.mkdir()

        watcher = sources.FileWatcher({
            'path': str(watch_dir),
            'glob': '**',
            'forbidden_roots': [str(secret_dir)],
        })
        try:
            self.assertTrue(watcher.refresh())
            self.assertTrue(watcher.complete)
            self.assertNotIn(str(secret_dir), watcher._watched)
            watcher.drain()

            # No spurious readiness before a file changes
            self.assertEqual(select.select([watcher.fd], [], [], 0.01)[0], [])

            target = watch_dir / 'hello.txt'
            target.write_text('v1')
            self.assertEqual(select.select([watcher.fd], [], [], 0.5)[0], [watcher.fd])
            self.assertTrue(watcher.drain())

            target.write_text('v2')
            self.assertEqual(select.select([watcher.fd], [], [], 0.5)[0], [watcher.fd])
            self.assertTrue(watcher.drain())

            target.unlink()
            self.assertEqual(select.select([watcher.fd], [], [], 0.5)[0], [watcher.fd])
            self.assertTrue(watcher.drain())
        finally:
            watcher.close()

    def test_retention_prunes_ephemera_history_and_aged_health_probes(self):
        root = dbs.initialize(self.base / 'events')
        old_at = time.time() - 100_000.0
        new_at = time.time() - 10.0
        with dbs.transaction(root) as db:
            dbs.put(db, 'ephemera', 'job_created', {
                'id': 'job_created', 'state': 'running', 'instance_created': True,
                'history': {'messages': ['huge'] * 100},
            })
            dbs.put(db, 'ephemera', 'job_creating', {
                'id': 'job_creating', 'state': 'running', 'instance_created': False,
                'history': {'messages': ['keep until created']},
            })
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at) VALUES(?,?,?,?,?,?)",
                ('p_old', 'system.health.probe', 'health.probe', '{}', 'sidecar', old_at),
            )
            db.execute(
                "INSERT INTO events(id,stream,type,payload,publisher,at) VALUES(?,?,?,?,?,?)",
                ('p_new', 'system.health.probe', 'health.probe', '{}', 'sidecar', new_at),
            )

        result = retention.prune(root)
        self.assertGreaterEqual(result['ephemera_compacted'], 1)
        self.assertEqual(result['health_probes_pruned'], 1)

        with contextlib.closing(dbs.connect(root)) as db:
            self.assertNotIn('history', dbs.require(db, 'ephemera', 'job_created'))
            self.assertIn('history', dbs.require(db, 'ephemera', 'job_creating'))
            remaining = [r[0] for r in db.execute("SELECT id FROM events WHERE type='health.probe'")]
            self.assertEqual(remaining, ['p_new'])
