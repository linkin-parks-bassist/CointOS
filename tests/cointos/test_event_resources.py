import tempfile
import time
import unittest
from pathlib import Path

from cointos import event_resources, sources as pollers, storage as dbs


class FakeService(dict):
    def __init__(self, root, config=None):
        self.root = Path(root)
        self.config = config or {}
        super().__init__(root=self.root,config=self.config)

    def __getitem__(self, key):
        return {'root': self.root, 'config': self.config}[key]


class EventResourcesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        dbs.initialize(self.root)
        self.fs = self.root / 'files'
        self.fs.mkdir()
        self.station_dir = self.root / 'station'
        self.station_dir.mkdir()
        self.service = FakeService(self.root)
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': str(self.station_dir),
                                          'filesystem_roots': [str(self.fs)], 'local_only': False})
            for name in ('alice', 'bob'):
                dbs.put(db, 'identities', name, {
                    'id': name, 'state': 'active', 'station': 'st', 'backend_location': 'local',
                    'publish': ['*'], 'subscribe': ['*'], 'definition': {'publish': ['*']},
                    'instance': 'exec_' + name, 'private_tree': str(self.root / name / '.knowledge')})
                dbs.put(db, 'actors', 'exec_' + name, {'execution': 'exec_' + name, 'identity': name, 'ephemeral': False})

    def tearDown(self):
        self.tmp.cleanup()

    def _actor(self, name='alice'):
        with dbs.transaction(self.root) as db:
            return dbs.require(db, 'actors', 'exec_' + name), dbs.require(db, 'identities', name), dbs.require(db, 'stations', 'st')

    def test_stream_truncation_setting(self):
        actor, ident, binding = self._actor()
        for value in (False, True):
            result = event_resources.manage(self.service, actor, ident, binding, 'create_stream',
                                            {'id':'notes.alice','truncate':value})
            self.assertIs(result['truncate'], value)
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, ident, binding, 'create_stream',
                                   {'id':'notes.alice','truncate':'false'})

    def test_stream_burst_interval(self):
        actor, ident, binding = self._actor()
        def create(seconds):
            return event_resources.manage(self.service, actor, ident, binding, 'create_stream',
                                          {'id':'notes.alice', 'burst_seconds':seconds})
        self.assertEqual(create(10)['burst_seconds'], 10)
        for invalid in (-1, True, '10', float('inf')):
            with self.assertRaises(ValueError):
                create(invalid)

    def test_stream_preempt_setting(self):
        actor, ident, binding = self._actor()
        def create(**body):
            return event_resources.manage(self.service, actor, ident, binding, 'create_stream',
                                          {'id':'notes.alice', **body})
        self.assertIs(create(preempt=False)['preempt'], False)
        self.assertIs(create()['preempt'], False)
        self.assertIs(create(preempt=True)['preempt'], True)
        for invalid in ('false', 1, 0, None):
            with self.assertRaises(ValueError):
                create(preempt=invalid)

    def test_stream_preemption_survives_registration_and_generation(self):
        from cointos import service
        stream = {'id': 'fixture.stream', 'delivery_mode': 'inject'}
        with self.assertRaises(ValueError):
            service.save_object(self.service, 'streams', dict(stream, preempt=1))
        service.save_object(self.service, 'streams', dict(stream, preempt=False))
        self.assertIs(service.save_object(self.service, 'streams', stream)['preempt'], False)
        with dbs.transaction(self.root) as db:
            dbs.put_generated_stream(db, dict(stream, system=True))
            saved = dbs.require(db, 'streams', stream['id'])
            self.assertIs(saved['preempt'], False)
            self.assertTrue(saved['system'])

    def test_create_stream_replay_and_cross_owner(self):
        actor, ident, binding = self._actor()
        first = event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'notes.alice'})
        self.assertEqual(first['id'], 'notes.alice')
        again = event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'notes.alice'})
        self.assertEqual(again, first)
        actor_b, ident_b, _ = self._actor('bob')
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor_b, ident_b, binding, 'create_stream', {'id': 'notes.alice'})

    def test_filesystem_poll_after_reconstruction(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.files'})
        receipt = event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'id': 'alice.files.src', 'kind': 'filesystem', 'stream': 'alice.files',
            'path': str(self.fs), 'file': True, 'glob': '*.txt', 'initial': 'baseline', 'poll_seconds': 0.5})
        self.assertEqual(receipt['id'], 'alice.files.src')
        with dbs.transaction(self.root) as db:
            source = dbs.require(db, 'sources', 'alice.files.src')
            cursor = dbs.require(db, 'cursors', source['id'])
        self.assertFalse(source['file'])
        # Old accepted configurations may contain an incorrect hint too.
        source['file'] = True
        # A file arriving immediately after tool acceptance is not swallowed as baseline.
        (self.fs / 'hello.txt').write_text('hi')
        observations, cursor = pollers.poll(source, cursor, time.time())
        self.assertEqual([o['type'] for o in observations], ['file.created'])
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'cursors', source['id'], cursor)
        rebuilt = FakeService(self.root)
        with dbs.transaction(rebuilt['root']) as db:
            stored = dbs.require(db, 'sources', 'alice.files.src')
            stored_cursor = dbs.get(db, 'cursors', 'alice.files.src')
        replay, _ = pollers.poll(stored, stored_cursor, time.time())
        self.assertEqual(replay, [])

    def test_scope_narrowing_and_local_only(self):
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'alice')
            ident['publish'] = ['allowed']
            ident['definition']['publish'] = ['allowed']
            dbs.put(db, 'identities', 'alice', ident)
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'allowed'})
        with dbs.transaction(self.root) as db:
            updated = dbs.require(db, 'identities', 'alice')
        self.assertIn('allowed', updated['publish'])
        self.assertNotIn('denied', updated['publish'])
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, updated, binding, 'configure_source', {
                'kind': 'timer', 'stream': 'denied', 'id': 'src.denied', 'every_seconds': 10})
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'elsewhere', {'id': 'elsewhere', 'owner': 'bob', 'local_only': True})
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, updated, {**binding, 'local_only': True},
                'configure_source', {'kind': 'startup', 'stream': 'elsewhere', 'id': 'src.local'})

    def test_source_requires_granted_stream_and_contained_path(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
                'kind': 'timer', 'stream': 'missing.stream', 'id': 'src.missing', 'every_seconds': 30})
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
                'kind': 'filesystem', 'stream': 'alice.events', 'id': 'src.esc', 'path': str(self.root / 'elsewhere')})

    def test_startup_and_timer_cases(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        startup = event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'startup', 'stream': 'alice.events', 'id': 'src.boot'})
        self.assertEqual(startup['kind'], 'startup')
        timer = event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'timer', 'stream': 'alice.events', 'id': 'src.tick', 'every_seconds': 30, 'message': 'tick'})
        self.assertEqual(timer['kind'], 'timer')
        with dbs.transaction(self.root) as db:
            stored = dbs.require(db, 'sources', 'src.tick')
        observations, cursor = pollers.poll(stored, None, time.time())
        observations, cursor = pollers.poll(stored, cursor, time.time() + 31)
        self.assertEqual([o['type'] for o in observations], ['timer.due'])
        duplicate, _ = pollers.poll(stored, cursor, time.time() + 31)
        self.assertEqual(duplicate, [])

    def test_timer_requires_single_form(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
                'kind': 'timer', 'stream': 'alice.events', 'id': 'src.none'})
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
                'kind': 'timer', 'stream': 'alice.events', 'id': 'src.multi', 'at': 1, 'cron': '* * * * *'})

    def test_remove_source_preserves_receipts(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'timer', 'stream': 'alice.events', 'id': 'src.keep', 'every_seconds': 60})
        removed = event_resources.manage(self.service, actor, ident, binding, 'remove_source', {'id': 'src.keep'})
        self.assertFalse(removed['enabled'])
        with dbs.transaction(self.root) as db:
            self.assertIsNotNone(dbs.require(db, 'sources', 'src.keep'))
        actor_b, ident_b, _ = self._actor('bob')
        with self.assertRaises(ValueError):
            event_resources.manage(self.service, actor_b, ident_b, binding, 'remove_source', {'id': 'src.keep'})

    def test_configure_source_updates_enabled_and_preserves_cursor(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'timer', 'stream': 'alice.events', 'id': 'src.tog', 'every_seconds': 60})
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'cursors', 'src.tog', {'next': time.time() + 60})
        updated = event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'timer', 'stream': 'alice.events', 'id': 'src.tog', 'every_seconds': 60, 'enabled': False})
        self.assertFalse(updated['enabled'])
        with dbs.transaction(self.root) as db:
            self.assertIsNotNone(dbs.get(db, 'cursors', 'src.tog'))
        changed = event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'timer', 'stream': 'alice.events', 'id': 'src.tog', 'every_seconds': 120, 'enabled': True})
        self.assertTrue(changed['enabled'])
        with dbs.transaction(self.root) as db:
            self.assertIsNone(dbs.get(db, 'cursors', 'src.tog'))

    def test_plugin_requires_allowlist_and_configurable(self):
        service = FakeService(self.root, {'source_plugins': {'known': {'module': 'cointos.sources', 'configurable': ['token']}}})
        actor, ident, binding = self._actor()
        event_resources.manage(service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        with self.assertRaises(ValueError):
            event_resources.manage(service, actor, ident, binding, 'configure_source', {
                'kind': 'plugin', 'stream': 'alice.events', 'id': 'src.plug', 'plugin': 'unknown'})
        with self.assertRaises(ValueError):
            event_resources.manage(service, actor, ident, binding, 'configure_source', {
                'kind': 'plugin', 'stream': 'alice.events', 'id': 'src.plug', 'plugin': 'known', 'module': 'evil'})

    def test_list_sources_owner_scoped(self):
        actor, ident, binding = self._actor()
        event_resources.manage(self.service, actor, ident, binding, 'create_stream', {'id': 'alice.events'})
        event_resources.manage(self.service, actor, ident, binding, 'configure_source', {
            'kind': 'startup', 'stream': 'alice.events', 'id': 'src.alice'})
        alice = event_resources.manage(self.service, actor, ident, binding, 'list_sources', {})
        actor_b, ident_b, _ = self._actor('bob')
        bob = event_resources.manage(self.service, actor_b, ident_b, binding, 'list_sources', {})
        self.assertEqual([r['id'] for r in alice], ['src.alice'])
        self.assertEqual(bob, [])


if __name__ == '__main__':
    unittest.main()
