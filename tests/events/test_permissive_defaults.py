"""Permissive-by-default tools and protected_roots -> forbidden_roots propagation."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_events import event_resources, grants, service, sources, spawning, storage as dbs, telegram


class PermissiveDefaultsAndProtectedMasking(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.personal = self.home / 'Personal'
        self.personal.mkdir()
        (self.personal / 'secret.txt').write_text('TOP_SECRET')
        self.projects = self.home / 'Projects'
        self.projects.mkdir()
        (self.projects / 'readme.txt').write_text('hello')
        self.config = {'protected_roots': [{'path': str(self.personal), 'allowed_identity': 'owner'}]}
        self.addCleanup(self.tmp.cleanup)

    def test_ancestor_cwd_allowed_when_unrestricted_and_forbidden_roots_computed(self):
        grants.validate_station_config({'directory': str(self.home)}, ['other'], self.config)
        self.assertEqual(grants.forbidden_roots(['other'], self.config), [str(self.personal)])
        self.assertEqual(grants.forbidden_roots(['owner'], self.config), [])
        self.assertEqual(grants.forbidden_roots(['child', 'owner'], self.config), [])
        with self.assertRaisesRegex(ValueError, 'directory'):
            grants.validate_station_config({'directory': str(self.personal)}, ['other'], self.config)
        with self.assertRaisesRegex(ValueError, 'directory'):
            grants.validate_station_config({'directory': str(self.personal / 'sub')}, ['other'], self.config)

    def test_station_binding_attaches_forbidden_roots_only_for_unauthorized_lineage(self):
        state_root = dbs.initialize(self.root / 'state')
        svc = {'root': state_root, 'url': 'http://generated', 'token': 'secret', 'config': self.config}
        station = {'directory': str(self.home), 'knowledge': False}
        other_binding = service.station_binding(svc, station, 'exec-other', lineage=['other'])
        self.assertEqual(other_binding.get('forbidden_roots'), [str(self.personal)])
        owner_binding = service.station_binding(svc, station, 'exec-owner', lineage=['owner'])
        self.assertNotIn('forbidden_roots', owner_binding)

    def test_spawning_defaults_tools_to_wildcard_and_preserves_narrowing(self):
        parent = {'station': 'open', 'backend': 'local', 'definition': {}}
        stations = {
            'open': {'id': 'open', 'directory': str(self.home)},
            'narrow': {'id': 'narrow', 'directory': str(self.home), 'tools': ['read']},
        }
        backends = {'local': {'location': 'local'}}
        resolved = spawning.resolve({}, parent, stations, backends)
        self.assertEqual(resolved['station']['tools'], ['*'])
        narrowed = spawning.resolve({}, parent, stations, backends, configuration={'tools': ['read']})
        self.assertEqual(narrowed['station']['tools'], ['read'])
        parent['definition']['spawn_stations'] = ['narrow']
        with self.assertRaisesRegex(ValueError, 'exceed station grants'):
            spawning.resolve({}, parent, stations, backends, station_id='narrow', configuration={'tools': ['shell']})

    def test_sources_and_event_resources_allow_broad_access_but_block_forbidden_and_symlinks(self):
        state_root = dbs.initialize(self.root / 'ev_state')
        svc = {'root': state_root, 'config': self.config}
        with dbs.transaction(state_root) as db:
            dbs.put(db, 'identities', 'other', {
                'id': 'other', 'state': 'active', 'station': 'st', 'backend_location': 'local',
                'publish': ['*'], 'definition': {'publish': ['*']}, 'instance': 'exec_other',
            })
            dbs.put(db, 'actors', 'exec_other', {'execution': 'exec_other', 'identity': 'other', 'ephemeral': False})
        actor = {'execution': 'exec_other', 'identity': 'other', 'ephemeral': False}
        with dbs.transaction(state_root) as db:
            ident = dbs.require(db, 'identities', 'other')
        binding = {'directory': str(self.home), 'forbidden_roots': [str(self.personal)]}
        event_resources.manage(svc, actor, ident, binding, 'create_stream', {'id': 'other.files'})
        # Allowed sibling outside station cwd (broad mode)
        event_resources.manage(svc, actor, ident, binding, 'configure_source', {
            'id': 'src.ok', 'kind': 'filesystem', 'stream': 'other.files', 'path': str(self.projects),
        })
        # Forbidden root rejected
        with self.assertRaisesRegex(ValueError, 'protected root'):
            event_resources.manage(svc, actor, ident, binding, 'configure_source', {
                'id': 'src.bad', 'kind': 'filesystem', 'stream': 'other.files', 'path': str(self.personal),
            })
        # Symlink inside Projects pointing to Personal/secret.txt blocked during poll
        escape = self.projects / 'leak.txt'
        escape.symlink_to(self.personal / 'secret.txt')
        obs, cursor = sources.files({'path': str(self.projects), 'read_roots': None, 'forbidden_roots': [str(self.personal)], 'glob': 'leak.txt', 'initial': 'all'}, None, 0)
        self.assertEqual(obs, [])
        self.assertNotIn(str(escape), cursor['files'])

    def test_telegram_blocks_forbidden_roots_and_symlinks(self):
        bound = telegram.bind(
            {'file_root': str(self.home), 'user_id': 1, 'chat_id': 1},
            {'directory': str(self.projects), 'forbidden_roots': [str(self.personal)]},
        )
        ordinary = self.home / 'outside-cwd.txt'
        ordinary.write_text('generated attachment')
        with patch.object(telegram, 'credentials', return_value='generated'), patch.object(telegram.api, 'request', return_value={'ok': True}) as request:
            telegram.call(bound, 'telegram_sendDocument', {'document': {'path': str(ordinary)}})
            request.assert_called_once()
        escape = self.projects / 'tg_leak.txt'
        escape.symlink_to(self.personal / 'secret.txt')
        with patch.object(telegram.api, 'request') as request:
            with self.assertRaisesRegex(ValueError, 'protected root'):
                telegram.call(bound, 'telegram_sendDocument', {'document': {'path': str(self.personal / 'secret.txt')}})
            with self.assertRaisesRegex(ValueError, 'protected root'):
                telegram.call(bound, 'telegram_sendDocument', {'document': {'path': str(escape)}})
            with self.assertRaisesRegex(ValueError, 'protected root'):
                telegram.call(bound, 'telegram_download_file', {'file_id': 'x', 'destination': str(self.personal / 'new.txt')})
            request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
