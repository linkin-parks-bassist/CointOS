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
            store.put(db, 'instances', 'coin', {'id': 'coin', 'backend': 'local', 'state': 'idle', 'priority': 1})

    def tearDown(self):
        self.tmp.cleanup()

    def test_configure_updates_priority_and_rejects_weight(self):
        instance = service.configure(self.service, 'coin', {'priority': 2.5})
        self.assertEqual(instance['priority'], 2.5)
        with self.assertRaises(ValueError):
            service.configure(self.service, 'coin', {'priority': 0})
        with self.assertRaises(ValueError):
            service.configure(self.service, 'coin', {'weight': 2})
        with self.assertRaises(ValueError):
            service.configure(self.service, 'coin', {'nice': 1})

    def test_external_client_priority_overrides_client_supplied_priority(self):
        client = {'driver': 'external', 'priority': 1}
        self.assertEqual(service.scheduling_tier(self.service, client)['priority'], 1)
        self.service['config']['external_client_priority'] = 100
        self.assertEqual(service.scheduling_tier(self.service, client)['priority'], 100)
        self.assertEqual(service.scheduling_tier(self.service, {'priority': 1000})['priority'], 1000)


if __name__ == '__main__':
    unittest.main()
