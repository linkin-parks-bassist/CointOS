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
                (base / 'io').write_text('rchar: 99999\nread_bytes: 1024\nwrite_bytes: 4096\n')
                (base / 'cgroup').write_text('0::/test\n')
            cgroup = proc / 'groups' / 'test'
            cgroup.mkdir(parents=True)
            (cgroup / 'memory.pressure').write_text(
                'some avg10=0.00 total=100\nfull avg10=0.00 total=20\n')
            (cgroup / 'memory.events').write_text('high 2\noom 0\noom_kill 0\n')
            (cgroup / 'memory.stat').write_text(
                'workingset_refault_file 15\npgmajfault 7\nanon 999\n')
            (proc / '14').mkdir()  # A process can disappear between enumeration and read.
            real_read = Path.read_text
            accessed = []

            def read(path, **kwargs):
                accessed.append(path.name)
                return real_read(path, **kwargs)

            with patch.object(Path, 'read_text', read):
                snapshot = read_process_io(proc, cgroup_root=proc / 'groups')
            self.assertEqual(set(accessed), {
                'stat', 'io', 'cgroup', 'memory.pressure', 'memory.events', 'memory.stat',
            })
            self.assertEqual(accessed.count('memory.pressure'), 1)
            self.assertEqual(snapshot['cgroups']['/test']['workingset_refault_file'], 15)
            self.assertNotIn('anon', snapshot['cgroups']['/test'])
            self.assertEqual(snapshot['skipped'], 1)
            self.assertEqual(snapshot['samples'][10], {
                'start_ticks': 123, 'ppid': 7, 'comm': 'scan (worker)', 'read_bytes': 1024,
                'write_bytes': 4096, 'major_faults': 0, 'cgroup': '/test',
            })
            capped = read_process_io(proc, limit=2)
            self.assertEqual(capped['examined'], 2)
            self.assertTrue(capped['truncated'])
            self.assertLessEqual(len(capped['samples']), 2)
            self.assertTrue(read_process_io(proc / 'absent')['unavailable'])

    def test_stat_faults_survive_io_permission_denial_and_cgroups_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid in range(10, 13):
                base = proc / str(pid)
                base.mkdir()
                fields = ['R', '2'] + ['0'] * 17 + ['123']
                fields[9] = '200'
                (base / 'stat').write_text(f'{pid} (kworker/17:2+events_freezable) '
                                           + ' '.join(fields))
                (base / 'io').write_text('read_bytes: 10\n')
                (base / 'cgroup').write_text(f'0::/worker{pid}\n')
                (proc / 'groups' / f'worker{pid}').mkdir(parents=True)
            real_read = Path.read_text
            groups = []

            def read(path, **kwargs):
                if path.name == 'io':
                    raise PermissionError('kernel worker I/O is protected')
                if path.name in {'memory.pressure', 'memory.events', 'memory.stat'}:
                    groups.append(path.parent.name)
                return real_read(path, **kwargs)

            with patch.object(Path, 'read_text', read):
                snapshot = read_process_io(proc, cgroup_root=proc / 'groups',
                                           cgroup_limit=1)
            self.assertEqual(len(snapshot['samples']), 3)
            self.assertEqual(snapshot['skipped'], 0)
            self.assertEqual(snapshot['io_skipped'], 3)
            self.assertEqual(snapshot['cgroup_skipped'], 3)
            self.assertEqual(len(set(groups)), 1)
            for row in snapshot['samples'].values():
                self.assertEqual(row['major_faults'], 200)
                self.assertNotIn('read_bytes', row)
            self.assertTrue(process_io_evidence(snapshot, snapshot, 1)['process_io']['partial'])

    def test_cgroup_budget_prioritizes_inference_over_unrelated_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid, group in ((10, '/unrelated'), (11, '/libpod-model/container'),
                               (12, '/cointos-health-diag-event.scope')):
                base = proc / str(pid)
                base.mkdir()
                fields = ['R', '2'] + ['0'] * 17 + ['123']
                (base / 'stat').write_text(f'{pid} (worker) ' + ' '.join(fields))
                (base / 'io').write_text('read_bytes: 0\n')
                (base / 'cgroup').write_text('0::' + group + '\n')
            snapshot = read_process_io(proc, cgroup_root=proc / 'groups', cgroup_limit=2)
            self.assertEqual(set(snapshot['cgroups']), {
                '/libpod-model/container', '/cointos-health-diag-event.scope',
            })
            self.assertEqual(read_process_io(proc, cgroup_limit=0)['cgroups'], {})

    def test_faults_and_cgroup_deltas_exclude_missing_reset_reuse_and_new_counters(self):
        def row(faults, start=1):
            return {'start_ticks': start, 'ppid': 2, 'comm': 'kworker',
                    'major_faults': faults, 'cgroup': '/'}
        before = {'samples': {pid: row(100) for pid in range(10)},
                  'cgroups': {'/': {'some_total_us': 100, 'full_total_us': 80,
                                   'high': 10, 'oom': 2}}}
        after = {'samples': {pid: row(100 + pid * 10) for pid in range(10)},
                 'cgroups': {'/': {'some_total_us': 200, 'full_total_us': 100,
                                  'high': 11, 'oom': 1, 'oom_kill': 4},
                             '/new': {'full_total_us': 5000}}}
        after['samples'][9] = row(10000, start=2)
        after['samples'][8] = row(1)
        del after['samples'][7]
        after['samples'][20] = row(10000)
        evidence = process_io_evidence(before, after, 2)['process_io']
        self.assertEqual(evidence['top_readers'], [])
        self.assertEqual([r['pid'] for r in evidence['top_major_faulters']], [6, 5, 4, 3, 2])
        self.assertEqual(evidence['top_major_faulters'][0]['major_faults_per_second'], 30)
        self.assertEqual(evidence['cgroup_deltas'], [{
            'cgroup': '/', 'delta': {'some_total_us': 100, 'full_total_us': 20, 'high': 1},
        }])
        zero = process_io_evidence(before, after, 0)['process_io']
        self.assertEqual(zero['top_major_faulters'], [])
        self.assertEqual(zero['cgroup_deltas'], [])
        before['cgroups']['/']['_inode'] = 10
        after['cgroups']['/']['_inode'] = 11
        self.assertEqual(process_io_evidence(before, after, 2)['process_io']['cgroup_deltas'], [])

    def test_malformed_cgroup_paths_do_not_escape_the_metadata_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            base = proc / '10'
            base.mkdir()
            fields = ['R', '2'] + ['0'] * 17 + ['123']
            (base / 'stat').write_text('10 (worker) ' + ' '.join(fields))
            (base / 'io').write_text('read_bytes: 0\n')
            (base / 'cgroup').write_text('0::/../../outside\n')
            snapshot = read_process_io(proc)
            self.assertNotIn('cgroup', snapshot['samples'][10])
            self.assertEqual(snapshot['cgroups'], {})
            self.assertEqual(snapshot['cgroup_skipped'], 1)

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

    def test_top_writers_rank_cap_and_reject_negative_write_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            fields = ['S', '1'] + ['0'] * 17 + ['77']
            good = proc / '10'
            good.mkdir()
            (good / 'stat').write_text('10 (curl) ' + ' '.join(fields))
            (good / 'io').write_text('read_bytes: 0\nwrite_bytes: 2048\n')
            (good / 'cgroup').write_text('0::/download.service\n')
            bad = proc / '11'
            bad.mkdir()
            (bad / 'stat').write_text('11 (curl) ' + ' '.join(fields))
            (bad / 'io').write_text('read_bytes: 512\nwrite_bytes: -1\n')
            (bad / 'cgroup').write_text('0::/download.service\n')
            snapshot = read_process_io(proc, cgroup_limit=0)
            self.assertEqual(snapshot['samples'][10]['write_bytes'], 2048)
            self.assertNotIn('read_bytes', snapshot['samples'][11])
            self.assertNotIn('write_bytes', snapshot['samples'][11])
            self.assertEqual(snapshot['io_skipped'], 1)

        def row(value, start=1):
            return {
                'start_ticks': start, 'ppid': 7, 'comm': 'curl',
                'read_bytes': 0, 'write_bytes': value, 'cgroup': '/download.service',
            }
        before = {'samples': {pid: row(100) for pid in range(10)}}
        after = {'samples': {pid: row(100 + pid * 1000) for pid in range(10)}}
        after['samples'][1] = row(999999, start=2)  # Reused PID.
        after['samples'][2] = row(1)  # Reset counter.
        del after['samples'][3]  # Exited process.
        after['samples'][20] = row(999999)  # No baseline.
        evidence = process_io_evidence(before, after, 2)['process_io']
        writers = evidence['top_writers']
        self.assertEqual(evidence['top_readers'], [])
        self.assertEqual([w['pid'] for w in writers], [9, 8, 7, 6, 5])
        self.assertEqual(writers[0]['write_bytes_delta'], 9000)
        self.assertEqual(writers[0]['write_bytes_per_second'], 4500)
        self.assertEqual(writers[0]['cgroup'], '/download.service')
        self.assertEqual(process_io_evidence(before, after, 0)['process_io']['top_writers'], [])

    def test_search_policy_remains_narrow_and_does_not_treat_head_as_a_bound(self):
        policy = (Path(__file__).resolve().parents[2] / 'templates/coordinator.md').read_text()
        for rule in (
            'smallest relevant directory',
            'Do not run broad recursive shell traversals or content searches',
            'such as find, du, grep -r or rg',
            'metadata-only traversal of a big tree still floods page cache and kernel slab',
            'Filtering with head does not bound traversal',
            'An incomplete search requires a narrower path',
        ):
            self.assertIn(rule, policy)
