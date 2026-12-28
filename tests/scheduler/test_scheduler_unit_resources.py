"""The scheduler cgroup must not starve the pinned inference engine on host OOM."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from cointos_scheduler import service

REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT = REPO_ROOT / 'systemd' / 'cointos-scheduler@.service'
WORKERS = REPO_ROOT / 'systemd' / 'cointos-workers.slice'


def _bytes(value):
    suffix = value[-1].upper()
    if suffix in ('K', 'M', 'G', 'T'):
        scale = {'K': 1024, 'M': 1024 ** 2, 'G': 1024 ** 3, 'T': 1024 ** 4}[suffix]
        return int(float(value[:-1]) * scale)
    return int(value)


class SchedulerUnitResourceTests(unittest.TestCase):
    def setUp(self):
        self.props = {}
        for line in UNIT.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line and not line.startswith(('#', ';', '[')) and '=' in line:
                key, value = line.split('=', 1)
                self.props[key.strip()] = value.strip()

    def test_scheduler_is_killed_before_halogen_engine(self):
        # The Halogen container sets flash_serve oom_score_adj=500 so the desktop
        # survives. Scheduler agent jobs must rank higher (more killable).
        self.assertGreater(int(self.props['OOMScoreAdjust']), 500)

    def test_scheduler_memory_is_bounded_below_host_headroom(self):
        high = _bytes(self.props['MemoryHigh'])
        maximum = _bytes(self.props['MemoryMax'])
        swap_maximum = _bytes(self.props['MemorySwapMax'])
        self.assertGreater(high, 0)
        self.assertLessEqual(high, maximum)
        self.assertLessEqual(maximum, 16 * 1024 ** 3)
        self.assertGreater(swap_maximum, 0)
        self.assertLessEqual(swap_maximum, 2 * 1024 ** 3)

    def test_worker_slice_bounds_aggregate_and_each_worker_scope_is_tighter(self):
        props = {}
        for line in WORKERS.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line and not line.startswith(('#', ';', '[')) and '=' in line:
                key, value = line.split('=', 1)
                props[key.strip()] = value.strip()
        high, maximum, swap_maximum = (_bytes(props[k]) for k in ('MemoryHigh', 'MemoryMax', 'MemorySwapMax'))
        worker_high = _bytes(service.WORKER_MEMORY_HIGH)
        worker_max = _bytes(service.WORKER_MEMORY_MAX)
        worker_swap = _bytes(service.WORKER_MEMORY_SWAP_MAX)
        self.assertLessEqual(high, maximum)
        self.assertLessEqual(maximum, 32 * 1024 ** 3)
        self.assertLessEqual(swap_maximum, 2 * 1024 ** 3)
        self.assertGreater(worker_high, 0)
        self.assertLessEqual(worker_high, worker_max)
        self.assertLess(worker_max, maximum)
        self.assertLessEqual(worker_swap, swap_maximum)
        # Four concurrent legitimate workers (detector sweep plus Android
        # builds) peaked near 17 GiB on 29 December 2026 and livelocked the
        # old 12G/16G aggregate slice; at least two full worker allowances
        # must fit under the aggregate soft cap.
        self.assertGreaterEqual(high, 2 * worker_high)

    def test_worker_limits_clear_measured_android_build_working_set(self):
        # A Gradle/Kotlin build plus headless emulator peaks around 6.7-7.6 GiB;
        # a multi-JVM test batch reached 10.4 GiB RAM plus 1 GiB swap on
        # 29 December 2026, livelocking the old 10G high limit.
        self.assertGreaterEqual(_bytes(service.WORKER_MEMORY_HIGH), 14 * 1024 ** 3)
        self.assertGreaterEqual(_bytes(service.WORKER_MEMORY_MAX), 16 * 1024 ** 3)

    def test_worker_launch_uses_bounded_scope_and_falls_back_without_systemd(self):
        root = Path('/tmp/generated-root')
        with patch.object(service.shutil, 'which', return_value='/usr/bin/systemd-run'), \
             patch.dict(service.os.environ, {'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/1000/bus'}):
            command = service.worker_launch_command({'root': root}, 'event_abc')
        self.assertEqual(command[:4], ['systemd-run', '--user', '--scope', '--quiet'])
        self.assertIn('--collect', command)
        self.assertIn(f'--slice={service.WORKER_SLICE}', command)
        self.assertIn(f'MemoryHigh={service.WORKER_MEMORY_HIGH}', command)
        self.assertIn(f'MemoryMax={service.WORKER_MEMORY_MAX}', command)
        self.assertIn(f'MemorySwapMax={service.WORKER_MEMORY_SWAP_MAX}', command)
        self.assertTrue(any(arg.startswith('--unit=cointos-worker-') for arg in command))
        self.assertEqual(command[command.index('--') + 1:],
                         [sys.executable, '-m', 'cointos_scheduler.worker', '--root', str(root), '--id', 'event_abc'])
        with patch.object(service.shutil, 'which', return_value=None):
            self.assertEqual(service.worker_launch_command({'root': root}, 'event_abc'),
                             [sys.executable, '-m', 'cointos_scheduler.worker', '--root', str(root), '--id', 'event_abc'])
        with patch.object(service.shutil, 'which', return_value='/usr/bin/systemd-run'), \
             patch.dict(service.os.environ, {'DBUS_SESSION_BUS_ADDRESS': ''}, clear=False), \
             patch.object(Path, 'exists', return_value=False):
            self.assertEqual(service.worker_launch_command({'root': root}, 'event_abc')[0], sys.executable)


if __name__ == '__main__':
    unittest.main()
