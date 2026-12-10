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

    def test_missing_instance_directory_is_tolerated(self):
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'gone', {'id': 'gone', 'state': 'deleted', 'created_at': 1.0})
        self.assertEqual(self.prune()['pruned'], [])


if __name__ == '__main__':
    unittest.main()
