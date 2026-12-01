import tempfile
import unittest
from pathlib import Path

from cointos_scheduler import service, store


class PriorityConfiguration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = store.initialize(Path(self.tmp.name))
        self.service = {'root': self.root, 'config': {'backends': {'local': {'location': 'local'}}}}
        with store.transaction(self.root) as db:
            store.put(db, 'instances', 'coin', {'id': 'coin', 'backend': 'local', 'state': 'idle', 'priority': 0, 'weight': 1})

    def tearDown(self):
        self.tmp.cleanup()

    def test_configure_updates_priority_and_weight(self):
        instance = service.configure(self.service, 'coin', {'priority': -3, 'weight': 2})
        self.assertEqual((instance['priority'], instance['weight']), (-3, 2))
        with self.assertRaises(ValueError):
            service.configure(self.service, 'coin', {'priority': 1.5})
        with self.assertRaises(ValueError):
            service.configure(self.service, 'coin', {'nice': 1})

    def test_external_client_weight_overrides_client_supplied_weight(self):
        client = {'driver': 'external', 'weight': 1}
        self.assertEqual(service.scheduling_tier(self.service, client)['weight'], 1)
        self.service['config']['external_client_weight'] = 100
        self.assertEqual(service.scheduling_tier(self.service, client)['weight'], 100)
        self.assertEqual(service.scheduling_tier(self.service, {'weight': 1000})['weight'], 1000)


if __name__ == '__main__':
    unittest.main()
