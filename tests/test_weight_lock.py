import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'halogen-weight-lock'


def load_weight_lock():
    loader = importlib.machinery.SourceFileLoader('weight_lock', str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class WeightLockPlanning(unittest.TestCase):
    def test_plan_chunks_splits_large_spans_and_preserves_bytes(self):
        weight_lock = load_weight_lock()
        spans = [(Path('a'), 0, 30), (Path('b'), 5, 10)]
        chunks = weight_lock.plan_chunks(spans, 16)
        self.assertEqual([sum(end - start for _, start, end in chunk) for chunk in chunks], [16, 16, 3])
        rebuilt = []
        for chunk in chunks:
            self.assertLessEqual(sum(end - start for _, start, end in chunk), 16)
            self.assertTrue(all(end - start > 0 for _, start, end in chunk))
            for path, start, end in chunk:
                rebuilt.append((path, start, end))
        self.assertEqual(
            sorted((str(path), start, end) for path, start, end in rebuilt),
            [('a', 0, 16), ('a', 16, 30), ('b', 5, 7), ('b', 7, 10)],
        )

    def test_collect_spans_caps_to_max_bytes_largest_first(self):
        weight_lock = load_weight_lock()
        weight_lock.SPARSE = False
        weight_lock.MODELS = Path('/nonexistent')
        weight_lock.MODEL_FILES = ('large', 'small')
        weight_lock.MAX_LOCK_BYTES = 40
        sizes = {'large': 100, 'small': 25}
        weight_lock.file_bounds = lambda path: (0, sizes[path.name])
        spans = weight_lock.collect_spans(weight_lock.MAX_LOCK_BYTES)
        self.assertEqual(spans, [(Path('/nonexistent/large'), 0, 40)])

    def test_subtract_locked_skips_already_locked_intervals(self):
        weight_lock = load_weight_lock()
        path = Path('weights')
        locked = {path: [(10, 20), (30, 40)]}
        spans = [(path, 0, 50)]
        self.assertEqual(
            weight_lock.subtract_locked(spans, locked),
            [(path, 0, 10), (path, 20, 30), (path, 40, 50)],
        )
        weight_lock.add_locked(locked, [(path, 20, 30), (path, 45, 60)])
        self.assertEqual(locked[path], [(10, 40), (45, 60)])

    def test_find_engine_process_picks_largest_rss_and_engine_alive_tracks_pid(self):
        import tempfile
        weight_lock = load_weight_lock()
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            for pid, comm, rss in ((10, 'flash_serve', 100), (11, 'flash_serve', 300), (12, 'other', 900)):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / 'comm').write_text(comm + '\n')
                (entry / 'status').write_text(f'Name:\t{comm}\nVmRSS:\t{rss} kB\n')
            self.assertEqual(weight_lock.find_engine_process('flash_serve', proc), (11, 300))
            self.assertTrue(weight_lock.engine_alive(11, 'flash_serve', proc))
            self.assertFalse(weight_lock.engine_alive(12, 'flash_serve', proc))
            self.assertFalse(weight_lock.engine_alive(99, 'flash_serve', proc))
            (proc / '11' / 'comm').unlink()
            self.assertFalse(weight_lock.engine_alive(11, 'flash_serve', proc))

    def test_worker_lost_residency_detects_locked_pages_dropped_from_rss(self):
        import tempfile
        weight_lock = load_weight_lock()
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            entry = proc / '20'
            entry.mkdir()
            (entry / 'status').write_text('Name:\tpython3\nVmRSS:\t13631488 kB\nVmLck:\t13631488 kB\n')
            self.assertEqual(weight_lock.worker_residency(20, proc), (13631488, 13631488))
            self.assertFalse(weight_lock.worker_lost_residency(20, proc))
            (entry / 'status').write_text('Name:\tpython3\nVmRSS:\t11765972 kB\nVmLck:\t13631488 kB\n')
            self.assertTrue(weight_lock.worker_lost_residency(20, proc))
            (entry / 'status').write_text('Name:\tpython3\nVmRSS:\t30000 kB\nVmLck:\t30000 kB\n')
            self.assertFalse(weight_lock.worker_lost_residency(20, proc))
            (entry / 'status').unlink()
            self.assertFalse(weight_lock.worker_lost_residency(20, proc))

    def test_replace_lock_worker_keeps_other_workers_locked(self):
        weight_lock = load_weight_lock()
        workers = {10: [('a', 0, 5)], 11: [('a', 5, 10)], 12: [('a', 10, 15)]}
        killed = []
        spawned = []

        def spawn(segments, chunk_bytes):
            spawned.append((segments, chunk_bytes))
            return {20: segments}, 5

        updated = weight_lock.replace_lock_worker(
            workers, 11, 5, spawn=spawn, kill=lambda pids: killed.extend(pids)
        )
        self.assertEqual(killed, [11])
        self.assertEqual(spawned, [([('a', 5, 10)], 5)])
        self.assertEqual(set(updated), {10, 12, 20})
        self.assertEqual(updated[10], [('a', 0, 5)])
        self.assertEqual(updated[12], [('a', 10, 15)])
        self.assertEqual(updated[20], [('a', 5, 10)])
        self.assertEqual(workers[11], [('a', 5, 10)])

    def test_replace_lock_worker_keeps_old_worker_when_spawn_fails(self):
        weight_lock = load_weight_lock()
        workers = {10: [('a', 0, 5)], 11: [('a', 5, 10)]}
        killed = []

        def spawn(segments, chunk_bytes):
            raise RuntimeError('mlock failed')

        with self.assertRaises(RuntimeError):
            weight_lock.replace_lock_worker(
                workers, 11, 5, spawn=spawn, kill=lambda pids: killed.extend(pids)
            )
        self.assertEqual(killed, [])
        self.assertEqual(set(workers), {10, 11})

    def test_collect_spans_default_halogen_shape(self):
        weight_lock = load_weight_lock()
        weight_lock.SPARSE = False
        weight_lock.MODELS = Path('/nonexistent')
        weight_lock.MODEL_FILES = ('one', 'two')
        weight_lock.MAX_LOCK_BYTES = 0
        weight_lock.file_bounds = lambda path: (0, 7)
        self.assertEqual(
            weight_lock.collect_spans(weight_lock.MAX_LOCK_BYTES),
            [(Path('/nonexistent/one'), 0, 7), (Path('/nonexistent/two'), 0, 7)],
        )


if __name__ == '__main__':
    unittest.main()
