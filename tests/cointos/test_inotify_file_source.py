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

    def test_source_loop_uses_inotify_for_filesystem_kind(self):
        import asyncio
        from unittest import mock
        from cointos import service as cointos_service

        async def run():
            watch_dir = self.base / 'fs_watched'
            watch_dir.mkdir()
            root = dbs.initialize(self.base / 'events_fs')
            tok_file = self.base / 'sched.token'
            tok_file.write_text('tok')
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'fs.stream', {'id': 'fs.stream'})
                dbs.put(db, 'sources', 'fs-src', {
                    'id': 'fs-src', 'kind': 'filesystem', 'stream': 'fs.stream',
                    'path': str(watch_dir), 'glob': '*', 'initial': 'baseline',
                    'poll_seconds': 60.0, 'enabled': True,
                })
            cfg = {'scheduler_url': 'http://127.0.0.1:1', 'scheduler_token_file': str(tok_file), 'poll_seconds': 60.0}
            app = cointos_service.application(root, cfg, 'http://127.0.0.1:0')
            svc = app['service']
            with mock.patch.object(cointos_service, 'sync_runtime_metadata', new=mock.AsyncMock(return_value=None)), \
                 mock.patch.object(cointos_service, 'tick', new=mock.AsyncMock(return_value=None)):
                app.freeze()
                await app.startup()
                try:
                    # Wait for baseline scan to complete and arm inotify.
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        with contextlib.closing(dbs.reader(root)) as db:
                            if dbs.get(db, 'cursors', 'fs-src') is not None:
                                break
                        await asyncio.sleep(0.02)
                    t0 = time.monotonic()
                    (watch_dir / 'note.eml').write_text('hello')
                    found = []
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        with contextlib.closing(dbs.reader(root)) as db:
                            found = [e for e in dbs.events(db, 'fs.stream') if e['type'] == 'file.created']
                        if found:
                            break
                        await asyncio.sleep(0.02)
                    elapsed = time.monotonic() - t0
                    self.assertEqual(len(found), 1)
                    self.assertLess(elapsed, 1.5)
                finally:
                    await app.shutdown()
                    await app.cleanup()

        asyncio.run(run())
