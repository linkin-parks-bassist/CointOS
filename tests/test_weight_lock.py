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
