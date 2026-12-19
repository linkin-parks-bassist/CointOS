import unittest

from cointos import priorities, spawning


class Priorities(unittest.TestCase):
    """Priorities govern lottery share and admission order: ephemera < interactive << coins."""

    def setUp(self):
        self.stations = {'desk': {'id': 'desk', 'tools': ['*']}}
        self.backends = {'local': {'location': 'local'}}

    def resolve(self, config, parent, **options):
        return spawning.resolve(config, {'station': 'desk', 'backend': 'local', **parent},
                                self.stations, self.backends, **options)

    def test_default_order(self):
        coin = priorities.identity({}, {})
        interactive = self.resolve({}, {'definition': {}, 'spawn_class': 'interactive'})['priority']
        ephemeral = self.resolve({}, {'definition': {}, 'spawn_class': 'ephemera'})['priority']
        self.assertGreater(coin, interactive)
        self.assertGreater(interactive, ephemeral)

    def test_coin_children_do_not_inherit_coin_priority(self):
        v = self.resolve({}, {'definition': {'priority': 1000}, 'spawn_class': 'ephemera'})
        self.assertEqual(v['priority'], priorities.DEFAULTS['ephemera'])

    def test_descendants_inherit_parent_job_priority_and_explicit_wins(self):
        job = {'definition': {'priority': 100}}
        self.assertEqual(self.resolve({}, job)['priority'], 100)
        self.assertEqual(self.resolve({}, job, configuration={'priority': 5})['priority'], 5)

    def test_config_overrides_classes_and_identity_definition_overrides_config(self):
        config = {'priorities': {'identities': 500, 'ephemera': 3}}
        priorities.validate(config)
        self.assertEqual(priorities.identity(config, {}), 500)
        self.assertEqual(priorities.identity(config, {'priority': 7}), 7)
        self.assertEqual(self.resolve(config, {'definition': {}, 'spawn_class': 'ephemera'})['priority'], 3)

    def test_identity_child_override_only_applies_at_direct_spawn(self):
        config = {'priorities': {'ephemera': 3, 'scheduled': 4, 'children_by_identity': {'alice': 7}}}
        priorities.validate(config)
        parent = {'id': 'alice', 'definition': {'priority': 19}, 'spawn_class': 'ephemera'}
        self.assertEqual(self.resolve(config, parent)['priority'], 7)
        self.assertEqual(self.resolve(config, parent, configuration={'priority': 5})['priority'], 5)
        self.assertEqual(self.resolve(config, dict(parent, id='bob'))['priority'], 3)
        self.assertEqual(self.resolve(config, dict(parent, spawn_class='interactive'))['priority'], 100)
        self.assertEqual(self.resolve(config, dict(parent, spawn_class=None))['priority'], 19)
        self.assertEqual(priorities.identity(config, parent['definition']), 19)

    def test_validation_rejects_bad_config_and_removed_weight(self):
        for bad in ({'coins': 1}, {'ephemera': 0}, {'interactive': -1}, {'ephemera': True},
                    {'scheduled': float('nan')}, {'children_by_identity': 1},
                    {'children_by_identity': {' ': 5}}, {'children_by_identity': {'alice': False}},
                    {'children_by_identity': {'alice': -1}}, {'children_by_identity': {'alice': float('inf')}},
                    {'ephemera': float('inf')}, {'ephemera': {'priority': 1}}):
            with self.assertRaises(ValueError):
                priorities.validate({'priorities': bad})
        with self.assertRaises(ValueError):
            self.resolve({}, {'definition': {'priority': 100}}, configuration={'weight': 5})


if __name__ == '__main__':
    unittest.main()
