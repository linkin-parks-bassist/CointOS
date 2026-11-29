"""Protected grants use declared paths and recorded ancestry, without reading data."""
import builtins
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from agent_events import grants


class ProtectedGrants(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.personal = self.root/'Personal'
        self.work = self.root/'Work'
        self.personal.mkdir(); self.work.mkdir()
        self.config = {'protected_roots': [{'path': str(self.personal), 'allowed_identity': 'personal'}]}
        self.addCleanup(self.tmp.cleanup)

    def check(self, path, lineage=('other',), **fields):
        station = {'directory': str(path), **fields}
        return grants.validate_station_config(station, lineage, self.config)

    def test_cwd_is_independent_when_explicit_roots_are_supplied(self):
        self.check(self.root, filesystem_roots=[str(self.work)])
        self.check(self.personal, filesystem_roots=[])
        for path in (self.personal, self.root):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'filesystem_roots'):
                self.check(self.work, filesystem_roots=[str(path)])
        (self.work/'private-root').symlink_to(self.personal)
        with self.assertRaises(ValueError):
            self.check(self.root, filesystem_roots=[str(self.work/'private-root')])
        self.check(self.root, ['personal'], filesystem_roots=[str(self.personal)])
        with self.assertRaises(ValueError):self.check(self.root, filesystem_roots='not-a-list')

    def test_recorded_root_and_descendants_may_share_protected_station(self):
        for lineage in (['personal'], ['child', 'personal'], ['grandchild', 'child', 'personal']):
            with self.subTest(lineage=lineage):
                self.check(self.personal, lineage, read_paths=[str(self.root)])
        for lineage in (None, [], ['other'], ['personal-child'], [' personal '], ['PERSONAL']):
            with self.subTest(lineage=lineage), self.assertRaises(ValueError):
                self.check(self.personal, lineage)

    def test_exact_descendant_and_ancestor_grants_are_denied(self):
        for path in (self.personal, self.personal/'future/file'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'directory'):
                self.check(path)
        for path in (self.root, Path('/')):
            with self.subTest(path=path):
                self.check(path)
                with self.assertRaisesRegex(ValueError, 'filesystem_roots'):
                    self.check(self.work, filesystem_roots=[str(path)])
        self.check(self.work)
        self.check(self.root/'Personal2')

    def test_all_declared_read_and_write_grants_are_checked(self):
        for field in ('read_paths', 'knowledge_read', 'knowledge_write'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                self.check(self.work, **{field: [str(self.work), str(self.personal/'file')]})
        with self.assertRaises(ValueError):
            grants.validate_station_config({'id':'personal', 'directory':str(self.personal)}, ['other'], self.config)

    def test_symlinks_traversal_and_dangling_paths_are_resolved(self):
        (self.work/'private').symlink_to(self.personal)
        (self.work/'home').symlink_to(self.root)
        (self.work/'future').symlink_to(self.personal/'missing/file')
        for path in (self.work/'private', self.work/'private/nested',
                     self.work/'future', self.work/'..'/'Personal'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.check(path)
        with self.assertRaisesRegex(ValueError, 'filesystem_roots'):
            self.check(self.work, filesystem_roots=[str(self.work/'home')])
        (self.root/'alias').symlink_to(self.root)
        config = {'protected_roots':[{'path':str(self.root/'alias/Personal')}]}
        with self.assertRaises(ValueError):
            grants.validate_station_config({'directory':str(self.personal)}, ['other'], config)
        (self.work/'loop1').symlink_to(self.work/'loop2')
        (self.work/'loop2').symlink_to(self.work/'loop1')
        with self.assertRaisesRegex(ValueError, 'cannot resolve'):
            self.check(self.work/'loop1')

    def test_checks_do_not_open_or_list_protected_content(self):
        (self.personal/'secret').write_text('generated secret')
        with (mock.patch.object(os,'listdir',side_effect=AssertionError('list')),
              mock.patch.object(os,'scandir',side_effect=AssertionError('list')),
              mock.patch.object(os,'open',side_effect=AssertionError('read')),
              mock.patch.object(builtins,'open',side_effect=AssertionError('read'))):
            with self.assertRaises(ValueError):self.check(self.personal/'secret')
            self.check(self.personal, ['personal'])

    def test_multiple_rules_and_deny_all_rule(self):
        config={'protected_roots':[
            {'path':str(self.personal), 'allowed_identities':['personal','delegate']},
            {'path':str(self.work)},
        ]}
        grants.validate_station_config({'directory':str(self.personal)}, ['delegate'], config)
        with self.assertRaises(ValueError):
            grants.validate_station_config({'directory':str(self.work)}, ['personal'], config)

    def test_invalid_boundary_inputs_fail_closed(self):
        cases=[({}, [], self.config), ({'directory':''}, [], self.config),
               ({'directory':'nul\x00path'}, [], self.config),
               ({'directory':str(self.work)}, 'personal', self.config),
               ({'directory':str(self.work)}, {'personal':True}, self.config),
               ({'directory':str(self.work),'read_paths':str(self.work)}, [], self.config),
               ({'directory':str(self.work),'read_paths':False}, [], self.config),
               ({'directory':str(self.work)}, [], {'protected_roots':{}}),
               ({'directory':str(self.work)}, [], {'protected_roots':'not a list'}),
               ({'directory':str(self.work)}, [], {'protected_roots':[{'path':None}]}),
               ({'directory':str(self.work)}, [], {'protected_roots':[{'path':[] }]}),
               ({'directory':str(self.work)}, [], {'protected_roots':[{'path':str(self.personal),'allowed_identity':'a','allowed_identities':['b']}]}),
               ({'directory':str(self.work)}, [], {'protected_roots':[{'path':str(self.personal),'allowed_identity':None}]})]
        for station,lineage,config in cases:
            with self.subTest(station=station,lineage=lineage,config=config), self.assertRaises(ValueError):
                grants.validate_station_config(station,lineage,config)


class MessageLocality(unittest.TestCase):
    def test_allowed_and_denied_destinations(self):
        for local,target in ((True,'local'),(False,'local'),(False,'hosted')):
            self.assertTrue(grants.validate_message(local,target))
        for local,target in ((True,'hosted'),(True,None),(False,None),(False,'remote'),(False,123)):
            with self.subTest(local=local,target=target),self.assertRaises(ValueError):
                grants.validate_message(local,target)
        for invalid in (1,0,'true',None):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                grants.validate_message(invalid,'local')
