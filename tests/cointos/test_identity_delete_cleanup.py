"""Regression tests ensuring identity deletion removes all operational traces."""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cointos import service, storage as dbs, telegram_replies
from tests.cointos.test_delivery_tick_recovery import ScriptedRuntime, _seed_identity


class IdentityDeleteCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='identity-delete-')
        self.addCleanup(self.tmp.cleanup)
        self.root = dbs.initialize(Path(self.tmp.name) / 'events')
        self.work = Path(self.tmp.name) / 'work'
        self.work.mkdir()
        self.state = {
            'root': self.root,
            'url': 'http://generated.invalid',
            'token': 'generated-token',
            'config': {'poll_seconds': 0.1},
            'delivery_lock': asyncio.Lock(),
            'source_locks': {},
            'source_tasks': {},
            'closing': False,
            'runtime_synced': True,
            'identity_scheduling_synced': True,
            'last_prune_at': time.monotonic(),
        }
        self.rt = ScriptedRuntime()
        patcher = patch.object(service, 'runtime', self.rt)
        patcher.start()
        self.addCleanup(patcher.stop)
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.messages', {
                'id': 'agent.messages',
                'delivery_mode': 'inject',
                'public_contacts': ['ghost', 'keeper'],
            })
            dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(self.work), 'tools': []})

    def _seed_full_identity(self, ident: str, *, station: str | None = None, state: str = 'active'):
        station_id = station or ident
        with dbs.transaction(self.root) as db:
            if dbs.get(db, 'stations', station_id) is None:
                dbs.put(db, 'stations', station_id, {'id': station_id, 'directory': str(self.work), 'tools': []})
        record = _seed_identity(self.state, ident, instance=f'event_{ident}_1')
        self.rt.add_instance(record['instance'], state='deleted' if state == 'deleted' else 'idle')
        ident_dir = self.root / 'identities' / ident
        (ident_dir / 'events').mkdir(parents=True, exist_ok=True)
        (ident_dir / 'agent.json').write_text('{"id": "' + ident + '", "event_delivery": "queue"}\n')
        with dbs.transaction(self.root) as db:
            record['station'] = station_id
            record['state'] = state
            dbs.put(db, 'identities', ident, record)
            dbs.put(db, 'actors', record['instance'], {'id': record['instance'], 'identity': ident, 'ephemeral': False})
            dbs.put(db, 'backend_policies', ident, {'id': ident, 'backend': 'local'})
            dbs.put(db, 'context_control', ident, {'id': ident, 'identity': ident, 'phase': 'normal'})
            dbs.put(db, 'subscriptions', f'messages.{ident}', {
                'id': f'messages.{ident}', 'stream': 'agent.messages', 'target': ident,
            })
            dbs.put(db, 'subscriptions', f'exhaustion.{ident}', {
                'id': f'exhaustion.{ident}', 'stream': 'agent.lifecycle', 'target': ident, 'action': 'respawn',
            })
            dbs.put(db, 'streams', f'agent.schedule.{ident}', {
                'id': f'agent.schedule.{ident}', 'owner': ident,
            })
            dbs.put(db, 'subscriptions', f'agent.schedule.{ident}', {
                'id': f'agent.schedule.{ident}', 'stream': f'agent.schedule.{ident}', 'target': ident,
            })
            src_id = f'schedule.{ident}.daily'
            dbs.put(db, 'sources', src_id, {
                'id': src_id, 'owner': ident, 'kind': 'timer', 'stream': f'agent.schedule.{ident}', 'enabled': True,
            })
            dbs.put(db, 'cursors', src_id, {'next': 123456.0})
            dbs.put(db, 'source_status', src_id, {'ok': True})
            dbs.put(db, 'obligations', f'obligation.{ident}.o1', {'id': f'obligation.{ident}.o1', 'identity': ident})
            dbs.put(db, 'task_watches', f'watch.{ident}.w1', {'id': f'watch.{ident}.w1', 'identity': ident})
            dbs.put(db, 'scheduled_ephemera', f'sched.{ident}.1', {'id': f'sched.{ident}.1', 'parent': ident})
            dbs.put(db, telegram_replies.KIND, f'{ident}:42', {'identity': ident, 'message_id': 42})
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                (f'deliv_{ident}', 'evt_1', ident, f'messages.{ident}', 'pending', None, None),
            )
        return record, ident_dir

    async def test_delete_removes_all_operational_traces_and_managed_directory(self):
        record, ident_dir = self._seed_full_identity('ghost')
        self.assertTrue(ident_dir.is_dir())

        res = await service.control_identity(self.state, 'ghost', 'delete', 'op-del-ghost')
        self.assertEqual(res['state'], 'deleted')
        self.assertEqual(res['desired_state'], 'deleted')
        self.assertFalse(ident_dir.exists())
        self.assertTrue(self.work.is_dir())  # external station directory preserved

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(dbs.require(db, 'identities', 'ghost')['state'], 'deleted')
            self.assertEqual(dbs.objects(db, 'subscriptions'), [])
            self.assertEqual(dbs.objects(db, 'sources'), [])
            self.assertIsNone(dbs.get(db, 'cursors', 'schedule.ghost.daily'))
            self.assertIsNone(dbs.get(db, 'source_status', 'schedule.ghost.daily'))
            self.assertIsNone(dbs.get(db, 'streams', 'agent.schedule.ghost'))
            self.assertEqual(dbs.require(db, 'streams', 'agent.messages')['public_contacts'], ['keeper'])
            self.assertIsNone(dbs.get(db, 'backend_policies', 'ghost'))
            self.assertIsNone(dbs.get(db, 'actors', record['instance']))
            self.assertIsNone(dbs.get(db, 'context_control', 'ghost'))
            self.assertEqual(dbs.objects(db, 'obligations'), [])
            self.assertEqual(dbs.objects(db, 'task_watches'), [])
            self.assertEqual(dbs.objects(db, 'scheduled_ephemera'), [])
            self.assertEqual(dbs.objects(db, telegram_replies.KIND), [])
            self.assertIsNone(dbs.get(db, 'stations', 'ghost'))
            deliv = db.execute("SELECT status, error FROM deliveries WHERE id='deliv_ghost'").fetchone()
            self.assertEqual(deliv['status'], 'cancelled')

        with self.assertRaisesRegex(ValueError, 'deleted identity cannot be resumed'):
            await service.control_identity(self.state, 'ghost', 'resume', 'op-resume-ghost')

    async def test_delete_on_already_deleted_identity_sweeps_legacy_remnants(self):
        record, ident_dir = self._seed_full_identity('ghost', state='deleted')
        self.assertTrue(ident_dir.is_dir())

        res = await service.control_identity(self.state, 'ghost', 'delete', 'op-resweep-ghost')
        self.assertEqual(res['state'], 'deleted')
        self.assertFalse(ident_dir.exists())
        self.assertIn('messages.ghost', res['cleanup']['subscriptions'])
        self.assertIn('ghost', res['cleanup']['stations'])
        self.assertIn('ghost', res['cleanup']['backend_policies'])
        self.assertIn(record['instance'], res['cleanup']['actors'])

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(dbs.objects(db, 'subscriptions'), [])
            self.assertIsNone(dbs.get(db, 'stations', 'ghost'))
            self.assertIsNone(dbs.get(db, 'backend_policies', 'ghost'))
            self.assertIsNone(dbs.get(db, 'actors', record['instance']))

    async def test_delete_preserves_station_still_used_by_another_active_identity(self):
        self._seed_full_identity('ghost', station='ghost')
        self._seed_full_identity('keeper', station='ghost')

        await service.control_identity(self.state, 'ghost', 'delete', 'op-del-shared')
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertIsNotNone(dbs.get(db, 'stations', 'ghost'))

    async def test_delete_preserves_managed_directory_a_live_identity_still_owns(self):
        _, ident_dir = self._seed_full_identity('ghost')
        successor, _ = self._seed_full_identity('keeper')
        successor['personal_directory'] = str(ident_dir)
        successor['definition']['personal_directory'] = str(ident_dir)
        successor['private_tree'] = str(ident_dir / '.knowledge')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'keeper', successor)

        res = await service.control_identity(self.state, 'ghost', 'delete', 'op-del-shared-dir')
        self.assertIsNone(res['cleanup']['directory_removed'])
        self.assertTrue(ident_dir.is_dir())
        self.assertTrue((ident_dir / 'agent.json').is_file())
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(dbs.require(db, 'identities', 'keeper')['state'], 'active')


if __name__ == '__main__':
    unittest.main()
