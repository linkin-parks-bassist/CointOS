from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos.health_sidecar import read_process_io, process_io_evidence


class PressureProcessIO(unittest.TestCase):
    def test_bounded_metadata_only_and_exited_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid in range(10, 13):
                base = proc / str(pid)
                base.mkdir()
                # stat suffix starts at field 3; starttime is field 22.
                fields = ['R', '7'] + ['0'] * 17 + ['123']
                (base / 'stat').write_text(f'{pid} (scan (worker)) ' + ' '.join(fields))
                (base / 'io').write_text('rchar: 99999\nread_bytes: 1024\n')
            (proc / '14').mkdir()  # A process can disappear between enumeration and read.
            real_read = Path.read_text
            accessed = []

            def read(path, **kwargs):
                accessed.append(path.name)
                return real_read(path, **kwargs)

            with patch.object(Path, 'read_text', read):
                snapshot = read_process_io(proc)
            self.assertEqual(set(accessed), {'stat', 'io'})
            self.assertEqual(snapshot['skipped'], 1)
            self.assertEqual(snapshot['samples'][10], {
                'start_ticks': 123, 'ppid': 7, 'comm': 'scan (worker)', 'read_bytes': 1024,
            })
            capped = read_process_io(proc, limit=2)
            self.assertEqual(capped['examined'], 2)
            self.assertTrue(capped['truncated'])
            self.assertLessEqual(len(capped['samples']), 2)
            self.assertTrue(read_process_io(proc / 'absent')['unavailable'])

    def test_rank_cap_and_exclude_exits_new_pids_reuse_and_reset(self):
        def row(value, start=1):
            return {'start_ticks': start, 'ppid': 7, 'comm': 'grep', 'read_bytes': value}
        before = {'samples': {pid: row(100) for pid in range(10)}}
        after = {'samples': {pid: row(100 + pid * 100) for pid in range(10)}}
        after['samples'][1] = row(10000, start=2)  # Reused PID.
        after['samples'][2] = row(1)  # Reset counter.
        del after['samples'][3]  # Exited process.
        after['samples'][20] = row(999999)  # No baseline.
        evidence = process_io_evidence(before, after, 2)['process_io']
        readers = evidence['top_readers']
        self.assertEqual([r['pid'] for r in readers], [9, 8, 7, 6, 5])
        self.assertEqual(readers[0]['read_bytes_per_second'], 450)
        self.assertFalse(evidence['partial'])
        self.assertEqual(process_io_evidence(before, after, 0)['process_io']['top_readers'], [])
        before['skipped'] = 1
        self.assertTrue(process_io_evidence(before, after, 2)['process_io']['partial'])

    def test_search_policy_remains_narrow_and_does_not_treat_head_as_a_bound(self):
        policy = (Path(__file__).resolve().parents[2] / 'templates/coordinator.md').read_text()
        for rule in (
            'smallest relevant directory',
            'Do not run broad recursive content searches',
            'Filtering with head does not bound traversal',
            'An incomplete search requires a narrower path',
        ):
            self.assertIn(rule, policy)
