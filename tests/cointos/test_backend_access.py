"""Backend authority survives stale state, migration and logical job replacement."""
import json
from pathlib import Path
import tempfile
import unittest
from cointos import backend_access, spawning, storage as dbs


class BackendAuthority(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(Path(self.temp.name))

    def test_migration_restores_explicit_grant_and_removes_competing_copies(self):
        # Raw SQL represents the old database before the new storage ingress exists.
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'professional', {'id': 'professional', 'allowed_providers': ['local', 'github-copilot']})
            legacy = {'id': 'professional', 'station': 'professional', 'allowed_providers': ['local'],
                      'definition': {'allowed_providers': ['local', 'github-copilot']}}
            db.execute('INSERT INTO objects VALUES(?,?,?)', ('identities', 'professional', json.dumps(legacy)))
        backend_access.migrate(self.root)
        with dbs.transaction(self.root) as db:
            record = dbs.require(db, 'identities', 'professional')
            self.assertNotIn('allowed_providers', record)
            self.assertNotIn('allowed_providers', record['definition'])
            self.assertEqual(backend_access.bind(db, record)['allowed_providers'], ['github-copilot', 'local'])
            backend_access.set_policy(db, 'professional', ['local'])
            # A stale full-record writer arrives after the explicit command.
            dbs.put(db, 'identities', 'professional', legacy)
        backend_access.migrate(self.root)
        with dbs.connect(self.root) as db:
            self.assertEqual(dbs.require(db, 'backend_policies', 'professional')['providers'], ['local'])
            self.assertNotIn('allowed_providers', dbs.require(db, 'identities', 'professional'))

    def test_migration_strips_grant_copies_from_materialized_agent_json(self):
        folder = self.root / 'identities' / 'professional'
        folder.mkdir(parents=True)
        config = {'id': 'professional', 'station': 'professional', 'backend': 'local',
                  'allowed_providers': ['local'], 'local_only': True,
                  'event_history': {'max_events': 5, 'trim_events': 2}}
        (folder / 'agent.json').write_text(json.dumps(config))
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'professional', {'id': 'professional', 'station': 'professional',
                                                       'definition': {'id': 'professional', 'allowed_providers': ['local']}})
        backend_access.migrate(self.root)
        stored = json.loads((folder / 'agent.json').read_text())
        self.assertNotIn('allowed_providers', stored)
        self.assertNotIn('local_only', stored)
        self.assertEqual(stored['backend'], 'local')
        self.assertEqual(stored['event_history'], {'max_events': 5, 'trim_events': 2})

    def test_job_continuation_and_stale_parent_station_share_one_policy(self):
        with dbs.transaction(self.root) as db:
            backend_access.set_policy(db, 'owner', ['local', 'github-copilot'])
            dbs.put(db, 'identities', 'owner', {'id': 'owner'})
            for ident in ('episode-1', 'episode-2'):
                dbs.put(db, 'ephemera', ident, {'id': ident, 'origin': 'logical-job', 'parent': 'owner',
                    'options': {'allowed_providers': ['local'], 'station': {'allowed_providers': ['local']}}})
            self.assertEqual(dbs.require(db, 'backend_policies', 'logical-job')['providers'], ['github-copilot', 'local'])
            backend_access.set_policy(db, 'logical-job', ['local'])
            for ident in ('episode-1', 'episode-2'):
                job = dbs.require(db, 'ephemera', ident)
                self.assertEqual(backend_access.bind(db, job)['allowed_providers'], ['local'])
                self.assertNotIn('allowed_providers', job['options'])
                self.assertNotIn('allowed_providers', job['options']['station'])
            self.assertIsNone(dbs.get(db, 'backend_policies', 'episode-2'))

    def test_unrestricted_grant_ignores_legacy_local_flags(self):
        with dbs.transaction(self.root) as db:
            backend_access.set_policy(db, 'agent', None)
            stale = {'id': 'agent', 'allowed_providers': ['local'], 'local_only': True, 'disclosure_local_only': True}
            dbs.put(db, 'identities', 'agent', stale)
            view = backend_access.bind(db, stale)
            self.assertIsNone(view['allowed_providers'])
            self.assertNotIn('local_only', view)
            self.assertNotIn('disclosure_local_only', view)

    def test_backend_admission_honours_the_exact_grant_for_local_and_hosted(self):
        for provider in ('local', 'github-copilot'):
            info = {'location': 'local' if provider == 'local' else 'hosted', 'provider': provider}
            self.assertFalse(spawning.backend_permitted(provider + '/model', info, allowed_providers=[]))
            self.assertTrue(spawning.backend_permitted(provider + '/model', info, allowed_providers=[provider]))

    def test_child_admission_reads_current_grant_and_replay_preserves_accepted_grant(self):
        with dbs.transaction(self.root) as db:
            backend_access.set_policy(db, 'parent', ['local', 'github-copilot'])
            stale_parent = {'id': 'parent', 'allowed_providers': ['local', 'github-copilot']}
            backend_access.set_policy(db, 'parent', ['local'])
            child = backend_access.create_child(db, 'child', stale_parent)
            self.assertEqual(child['providers'], ['local'])
            backend_access.set_policy(db, 'parent', None)
            self.assertEqual(backend_access.create_child(db, 'child', stale_parent), child)

    def test_legacy_child_migration_inherits_restored_parent_instead_of_tainted_options(self):
        with dbs.transaction(self.root) as db:
            parent = {'id': 'owner', 'allowed_providers': ['local'], 'definition': {'allowed_providers': ['local', 'github-copilot']}}
            child = {'id': 'child', 'origin': 'child', 'parent': 'owner', 'options': {'allowed_providers': ['local']}}
            for kind, agent in [('identities', parent), ('ephemera', child)]:
                db.execute('INSERT INTO objects VALUES(?,?,?)', (kind, agent['id'], json.dumps(agent)))
        backend_access.migrate(self.root)
        with dbs.connect(self.root) as db:
            self.assertEqual(dbs.require(db, 'backend_policies', 'child')['providers'], ['github-copilot', 'local'])
