"""Private cleanup erases bytes without a whole-runtime database rewrite."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos_scheduler import privacy, store


class PrivateScrubStorageTests(unittest.TestCase):
    def test_secure_cleanup_erases_overflow_bytes_without_vacuum(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = store.initialize(Path(temporary))
            marker = 'GENERATED_PRIVATE_ERASURE_MARKER_'
            secret = marker * 4096
            with store.transaction(root) as db:
                store.put(db, 'instances', 'private', {
                    'id': 'private', 'privacy': {'diagnostics': False},
                })
                store.put(db, 'requests', 'done', {
                    'id': 'done', 'instance': 'private', 'state': 'complete',
                    'text': secret, 'context': {'secret': secret},
                    'history': [secret],
                })
                store.put(db, 'requests', 'unfinished', {
                    'id': 'unfinished', 'instance': 'private', 'state': 'running',
                    'text': 'required-operational-input',
                })
                store.put(db, 'inference', 'inference', {
                    'id': 'inference', 'instance': 'private',
                    'state': 'complete', 'native': {'secret': secret},
                })
                store.put(db, 'transcripts', 'private', {'secret': secret})
                store.emit(db, 'private', 'output', {'secret': secret})
                store.put(db, 'unrelated', 'large', {'keep': 'public' * 100000})
            # Put the original secret on database pages, not just in WAL.
            with contextlib.closing(store.connect(root)) as db:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            self.assertIn(marker.encode(), (root / 'state.sqlite3').read_bytes())
            original_connect = store.connect
            statements = []

            def traced_connect(path):
                db = original_connect(path)
                db.set_trace_callback(statements.append)
                return db

            with patch.object(store, 'connect', side_effect=traced_connect):
                privacy.scrub_completed(root, 'private')

            self.assertFalse(any(s.strip().upper().startswith('VACUUM') for s in statements))
            for name in ('state.sqlite3', 'state.sqlite3-wal'):
                path = root / name
                if path.exists():
                    self.assertNotIn(marker.encode(), path.read_bytes(), name)
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.require(db, 'requests', 'unfinished')['text'],
                                 'required-operational-input')
                self.assertEqual(store.require(db, 'unrelated', 'large')['keep'],
                                 'public' * 100000)
                self.assertGreater(db.execute('PRAGMA freelist_count').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
