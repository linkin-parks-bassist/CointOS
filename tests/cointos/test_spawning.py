import unittest
from cointos import spawning


class Defaults(unittest.TestCase):
    def setUp(self):
        self.parent = {'allowed_providers': ['local'], 'station': 'desk', 'backend': 'cloud', 'definition': {'priority': 4}}
        self.stations = {'desk': {'id': 'desk', 'tools': ['read'], 'local_only': True}, 'other': {'id': 'other', 'tools': []}}
        self.backends = {'local': {'location': 'local'}, 'cloud': {'location': 'hosted'}}

    def resolve(self, **options):
        return spawning.resolve({}, self.parent, self.stations, self.backends, **options)

    def test_heavy_defaults_choose_local_despite_hosted_parent(self):
        v = self.resolve()
        self.assertEqual(v['backend'], 'local')
        self.assertFalse(v['compaction'])
        self.assertFalse(self.resolve(backend='local')['compaction'])
        fallback = self.resolve(backend='hosted_default')
        self.assertEqual(fallback['backend'], 'local')
        self.assertFalse(fallback['compaction'])
        self.assertTrue(self.resolve(configuration={'compaction': True})['compaction'])
        self.assertTrue(v['notify_parent'])
        self.assertEqual((v['parent_knowledge'], v['priority']), ('read', 4))

    def test_explicit_controls_and_station_grants(self):
        self.parent['definition']['spawn_stations'] = ['other']
        v = self.resolve(
            station_id='other',
            configuration={
                'tools': [], 'priority': 3,
                'instructions': 'Generated job behavior.',
                'parent_knowledge': 'none', 'notify_parent': False, 'compaction': False,
            },
        )
        self.assertIn('Generated job behavior.', v['instructions'])
        self.assertEqual(v['instructions'], 'Generated job behavior.')
        self.assertFalse(v['notify_parent'])
        self.assertFalse(v['compaction'])
        with self.assertRaisesRegex(ValueError, 'parent knowledge'):
            self.resolve(backend='cloud', station_id='other')
        with self.assertRaises(ValueError):
            self.resolve(backend='cloud', station_id='other', configuration={'parent_knowledge': 'none'})
        self.parent['allowed_providers'] = None
        v = self.resolve(backend='cloud', station_id='other', configuration={'parent_knowledge': 'none'})
        self.assertEqual(v['backend'], 'cloud')

    def test_missing_local_never_falls_back_to_hosted_while_multiple_locals_converge(self):
        self.backends.pop('local')
        with self.assertRaisesRegex(ValueError, 'default_local_backend'):
            self.resolve()
        self.backends.update(b={'location': 'local'}, a={'location': 'local'})
        # Deterministic local fallback instead of refusing to spawn when >1 local backend exists.
        self.assertEqual(self.resolve()['backend'], 'a')
        # Prefers parent's own local backend when parent is local.
        self.parent['backend'] = 'b'
        self.assertEqual(self.resolve()['backend'], 'b')
        # Prefers explicit default_local_backend when valid.
        v = spawning.resolve({'default_local_backend': 'a'}, self.parent, self.stations, self.backends)
        self.assertEqual(v['backend'], 'a')
        # Stale/removed default_local_backend falls through to available local backends instead of bricking spawns.
        v = spawning.resolve({'default_local_backend': 'removed-local'}, self.parent, self.stations, self.backends)
        self.assertEqual(v['backend'], 'b')
        # Explicit default_local_backend pointing to a hosted backend is still refused.
        with self.assertRaisesRegex(ValueError, 'default_local_backend'):
            spawning.resolve({'default_local_backend': 'cloud'}, self.parent, self.stations, self.backends)

    def test_empty_string_normalization_and_unknown_station(self):
        v = self.resolve(backend='', station_id='')
        self.assertEqual(v['backend'], 'local')
        self.assertEqual(v['station_id'], 'desk')
        self.parent['definition']['spawn_stations'] = ['ghost']
        with self.assertRaisesRegex(ValueError, 'unknown station'):
            self.resolve(station_id='ghost')

    def test_invalid_controls_refuse_before_mutation(self):
        for options in (
            {'weight': 0}, {'weight': float('nan')}, {'priority': True},
            {'tools': ['shell']}, {'parent_knowledge': 'all'}, {'notify_parent': 1}, {'instructions': ''},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.resolve(configuration=options)
        with self.assertRaisesRegex(ValueError, 'station is not granted'):
            self.resolve(station_id='other')
