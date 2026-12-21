"""The scheduler cgroup must not starve the pinned inference engine on host OOM."""
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT = REPO_ROOT / 'systemd' / 'cointos-scheduler@.service'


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


if __name__ == '__main__':
    unittest.main()
