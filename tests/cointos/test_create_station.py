"""Tests for survivable station creation/grants and the create_station agent tool."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cointos import context, service, spawning, storage as dbs


class CreateStationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='create-station-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = dbs.initialize(self.base / 'state')
        self.projects = self.base / 'projects'
        self.projects.mkdir()
        self.sub = self.projects / 'demo-app'
        (self.sub / '.knowledge' / 'where' / 'am').mkdir(parents=True)
        (self.sub / '.knowledge' / 'where' / 'am' / 'i.md').write_text('Demo orientation.\n')
        self.forbidden = self.projects / 'forbidden-sub'
        self.forbidden.mkdir()
        self.protected = self.projects / 'protected-sub'
        self.protected.mkdir()
        self.outside = self.base / 'outside'
        self.outside.mkdir()

        self.svc = {
            'root': self.root,
            'url': 'http://127.0.0.1:0',
            'token': 'tok',
            'config': {
                'protected_roots': [{'path': str(self.protected), 'allowed_identity': 'privileged'}],
            },
        }
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'projects', {
                'id': 'projects',
                'directory': str(self.projects),
                'forbidden_roots': [str(self.forbidden)],
                'tools': ['read', 'grep'],
            })
            dbs.put(db, 'identities', 'alpha', {
                'id': 'alpha',
                'state': 'active',
                'station': 'projects',
                'backend': 'local',
                'instance': 'event_alpha',
                'definition': {
                    'id': 'alpha',
                    'station': 'projects',
                    'backend': 'local',
                    'spawn_stations': ['projects'],
                    'agent_tools': ['*'],
                },
            })
            dbs.put(db, 'actors', 'event_alpha', {'id': 'event_alpha', 'identity': 'alpha', 'ephemeral': False})
            dbs.put(db, 'ephemera', 'event_child', {
                'id': 'event_child', 'origin': 'event_child', 'parent': 'alpha', 'state': 'running',
                'station': 'projects', 'options': {'agent_tools': ['*']},
            })
            dbs.put(db, 'actors', 'event_child', {'id': 'event_child', 'identity': 'alpha', 'ephemeral': True})

        self.alpha_dir = self.root / 'identities' / 'alpha'
        self.alpha_dir.mkdir(parents=True)
        (self.alpha_dir / 'agent.json').write_text(json.dumps({
            'id': 'alpha', 'station': 'projects', 'backend': 'local',
            'spawn_stations': ['projects'], 'startup_knowledge': ['where/am/i.md'],
        }))
        self.actor = {'identity': 'alpha', 'execution': 'event_alpha', 'ephemeral': False}
        self.child_actor = {'identity': 'alpha', 'execution': 'event_child', 'ephemeral': True}
        async def _fake_runtime(svc, path, body=None):
            return {'revision': 1, 'requests': [], 'phase': 'running', 'instance': {'id': path.split('/')[1], 'state': 'running'}}
        patcher = mock.patch.object(service, 'runtime', side_effect=_fake_runtime)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_persistent_agent_can_create_substation_and_keep_delivering(self):
        res = await service.tool(self.svc, self.actor, 'create_station', {
            'id': 'alpha-demo',
            'directory': str(self.sub),
        })
        self.assertEqual(res['id'], 'alpha-demo')
        self.assertEqual(res['directory'], str(self.sub.resolve()))
        self.assertEqual(res['forbidden_roots'], [str(self.forbidden)])
        self.assertEqual(res['tools'], ['read', 'grep'])
        self.assertIn('alpha-demo', res['spawn_stations'])

        # Both SQLite and agent.json are synced.
        with contextlib.closing(dbs.connect(self.root)) as db:
            ident = dbs.require(db, 'identities', 'alpha')
            stations = {s['id']: s for s in dbs.objects(db, 'stations')}
        self.assertIn('alpha-demo', ident['definition']['spawn_stations'])
        agent_cfg = json.loads((self.alpha_dir / 'agent.json').read_text())
        self.assertIn('alpha-demo', agent_cfg['spawn_stations'])

        # Delivery packet succeeds without locking up.
        ev = {'id': 'ev1', 'seq': 1, 'stream': 'agent.messages', 'type': 'message.sent',
              'publisher': 'sys', 'at': 1.0, 'payload': {'text': 'ping'}}
        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt = context.packet(self.alpha_dir, ident['definition'], [ev], ev)
            self.assertIn('[#1 ', pkt['text'])

        # Spawning on the newly created station works immediately.
        opts = spawning.resolve(
            self.svc['config'], ident, stations, {'local': {'location': 'local', 'model': 'm'}},
            backend='local', station_id='alpha-demo',
        )
        self.assertEqual(opts['station_id'], 'alpha-demo')
        self.assertEqual(opts['station']['directory'], str(self.sub.resolve()))

        # Idempotent repeat with same settings succeeds.
        again = await service.tool(self.svc, self.actor, 'create_station', {
            'id': 'alpha-demo',
            'directory': str(self.sub),
        })
        self.assertEqual(again['id'], 'alpha-demo')

    async def test_create_station_enforces_containment_and_ceilings(self):
        # Ephemera cannot create stations.
        with self.assertRaisesRegex(ValueError, 'persistent identity'):
            await service.tool(self.svc, self.child_actor, 'create_station', {
                'id': 'child-st', 'directory': str(self.sub),
            })

        # Directory outside granted stations refused.
        with self.assertRaisesRegex(ValueError, 'already-granted'):
            await service.tool(self.svc, self.actor, 'create_station', {
                'id': 'escape', 'directory': str(self.outside),
            })

        # Forbidden root overlap refused.
        with self.assertRaisesRegex(ValueError, 'forbidden root'):
            await service.tool(self.svc, self.actor, 'create_station', {
                'id': 'forb', 'directory': str(self.forbidden),
            })

        # Protected root overlap refused.
        with self.assertRaisesRegex(ValueError, 'protected path grant'):
            await service.tool(self.svc, self.actor, 'create_station', {
                'id': 'prot', 'directory': str(self.protected),
            })

        # Tool escalation beyond base station refused.
        with self.assertRaisesRegex(ValueError, 'exceed base station grants'):
            await service.tool(self.svc, self.actor, 'create_station', {
                'id': 'escalate', 'directory': str(self.sub), 'tools': ['*'],
            })

        # Conflicting settings for an existing station ID refused.
        await service.tool(self.svc, self.actor, 'create_station', {
            'id': 'alpha-demo', 'directory': str(self.sub),
        })
        with self.assertRaisesRegex(ValueError, 'different settings'):
            await service.tool(self.svc, self.actor, 'create_station', {
                'id': 'alpha-demo', 'directory': str(self.projects),
            })


if __name__ == '__main__':
    unittest.main()
