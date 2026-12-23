"""WAL allocation reclamation must preserve durability and pinned readers."""
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos_scheduler import store


class StoreWalTests(unittest.TestCase):
    def test_every_connection_sets_limit_and_full_durability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            for _ in range(2):
                with contextlib.closing(store.connect(root)) as db:
                    self.assertEqual(db.execute('PRAGMA journal_size_limit').fetchone()[0],
                                     64 * 1024 * 1024)
                    self.assertEqual(db.execute('PRAGMA synchronous').fetchone()[0], 2)
                    self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_reclaims_allocation_after_reader_releases_without_losing_records(self):
        # Exercise the production connection policy with a small test budget.
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, 'WAL_JOURNAL_SIZE_LIMIT', 65536):
            root = store.initialize(tmp)
            with contextlib.closing(store.connect(root)) as writer, \
                    contextlib.closing(store.connect(root)) as reader:
                writer.execute('PRAGMA wal_autocheckpoint=0')
                store.put(writer, 'test', 'before', {'value': 'original'})
                writer.commit()
                reader.execute('BEGIN')
                self.assertEqual(store.require(reader, 'test', 'before')['value'], 'original')
                store.put(writer, 'test', 'bulk', {'value': 'x' * 262144})
                writer.commit()
                wal = Path(tmp) / 'state.sqlite3-wal'
                self.assertGreater(wal.stat().st_size, 65536)
                writer.execute('PRAGMA wal_checkpoint(PASSIVE)')
                # A pinned snapshot is neither forcibly evicted nor silently advanced.
                self.assertIsNone(store.get(reader, 'test', 'bulk'))
                self.assertGreater(wal.stat().st_size, 65536)
                reader.rollback()
                result = writer.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
                self.assertEqual(result[0], 0)
                self.assertEqual(result[1], result[2])
                store.put(writer, 'test', 'after', {'value': 'retained'})
                writer.commit()
                self.assertLessEqual(wal.stat().st_size, 65536)
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.require(db, 'test', 'bulk')['value'], 'x' * 262144)
                self.assertEqual(store.require(db, 'test', 'after')['value'], 'retained')


if __name__ == '__main__':
    unittest.main()


def test_pool_reuses_reads_until_commit_or_owner_change(tmp_path):
    from cointos_scheduler import service
    root = store.initialize(tmp_path)
    with store.transaction(root) as db:
        store.put(db, 'instances', 'a', {'state': 'running'})
        changed = db.total_changes
        store.put(db, 'instances', 'a', {'state': 'running'})
        assert db.total_changes == changed
    with contextlib.closing(store.reader(root)) as reader:
        first = service._dispatch_instances(reader, {'a'}, None)
        assert service._dispatch_instances(reader, {'a'}, first) is first
        assert service._dispatch_instances(reader, {'a', 'b'}, first)[1]['b'] is None
        with store.transaction(root) as db:
            store.put(db, 'instances', 'a', {'state': 'paused'})
        assert service._dispatch_instances(reader, {'a'}, first)[1]['a']['state'] == 'paused'
