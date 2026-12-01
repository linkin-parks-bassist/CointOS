"""Focused regression: stale system-document root grants must not persist."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from cointos import knowledge


class EnvironmentRoots(unittest.TestCase):
    def test_stale_system_root_grants_are_pruned(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'identity'
            root = Path(temporary) / 'cointos-scheduler' / 'knowledge'
            with patch.object(knowledge, 'system_trees', return_value={'cointos-scheduler': root}):
                knowledge.environment(folder)
            registry_file = folder / 'knowledge-tools/roots.json'
            first = json.loads(registry_file.read_text())
            self.assertIn('cointos-scheduler', first['roots'])

            with patch.object(knowledge, 'system_trees', return_value={}):
                knowledge.environment(folder)
            second = json.loads(registry_file.read_text())
            self.assertNotIn('cointos-scheduler', second['roots'],
                             'a system root that is no longer installed must not remain access=allow')


if __name__ == '__main__':
    unittest.main()
