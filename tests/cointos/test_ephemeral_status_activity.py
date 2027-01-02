"""Focused tests for last_activity_at and idle_seconds in ephemeral_status."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from cointos import service, storage as dbs


class EphemeralStatusActivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        dbs.initialize(self.root)
        self.svc = {'root': self.root, 'config': {'backends': {'local': {'location': 'local'}}}}
        self.parent_actor = {
            'identity': 'coin',
            'execution': 'exec_coin',
            'ephemeral': False,
            'locality': 'local',
            'provider': 'local',
        }
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'main', {'id': 'main', 'directory': str(self.root)})
            dbs.put(db, 'identities', 'coin', {
                'id': 'coin', 'state': 'active', 'station': 'main', 'backend': 'local',
                'instance': 'exec_coin', 'definition': {},
            })
            for job_id, name in (('job_active', 'ActiveChild'), ('job_stalled', 'SilentChild'), ('job_new', 'UnstartedChild')):
                dbs.put(db, 'ephemera', job_id, {
                    'id': job_id, 'origin': job_id, 'name': name, 'parent': 'coin',
                    'station': 'main', 'backend': 'local', 'state': 'running',
                    'created_at': 1000.0, 'options': {'priority': 2},
                })

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_ephemeral_status_reports_active_long_idle_and_unstarted_children(self):
        now = time.time()
        recent_ts = now - 4.0
        hour_ago_ts = now - 3600.0

        snapshots = {
            'job_active': {
                'phase': 'running',
                'revision': 7,
                'instance': {'id': 'job_active', 'state': 'idle', 'created_at': now - 300.0},
                'requests': [{'id': 'r1', 'state': 'running', 'admitted_at': now - 120.0}],
                'activity': {'busy': True, 'doing': 'tool', 'tool': 'shell', 'since': recent_ts, 'turn_since': now - 120.0},
                'last_activity_at': recent_ts,
            },
            'job_stalled': {
                'phase': 'running',
                'revision': 3,
                'instance': {'id': 'job_stalled', 'state': 'idle', 'created_at': now - 4000.0},
                'requests': [{'id': 'r2', 'state': 'running', 'admitted_at': hour_ago_ts}],
                'activity': {'busy': True, 'doing': 'model', 'tool': None, 'since': hour_ago_ts, 'turn_since': hour_ago_ts},
                'last_activity_at': hour_ago_ts,
            },
            'job_new': {
                'phase': 'queued',
                'revision': 1,
                'instance': {'id': 'job_new', 'state': 'idle', 'created_at': now - 10.0},
                'requests': [{'id': 'r3', 'state': 'queued', 'created_at': now - 10.0}],
                'activity': None,
                'last_activity_at': None,
            },
        }

        async def fake_runtime(svc, path, body=None):
            ident = path.split('/')[1]
            if ident == 'exec_coin':
                return {'phase': 'running', 'revision': 1, 'instance': {'id': 'exec_coin', 'state': 'idle'}, 'requests': []}
            return snapshots[ident]

        with patch.object(service, 'runtime', side_effect=fake_runtime):
            active = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'ActiveChild'})
            self.assertEqual(active['state'], 'running')
            self.assertEqual(active['last_activity_at'], recent_ts)
            self.assertGreaterEqual(active['idle_seconds'], 3.5)
            self.assertLess(active['idle_seconds'], 15.0)

            stalled_first = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'SilentChild'})
            stalled_second = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'SilentChild'})
            self.assertEqual(stalled_first['state'], 'running')
            self.assertEqual(stalled_first['last_activity_at'], hour_ago_ts)
            self.assertEqual(stalled_second['last_activity_at'], hour_ago_ts)
            self.assertGreaterEqual(stalled_first['idle_seconds'], 3599.0)

            unstarted = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'UnstartedChild'})
            self.assertEqual(unstarted['state'], 'queued')
            self.assertIsNone(unstarted['last_activity_at'])
            self.assertIsNone(unstarted['idle_seconds'])


if __name__ == '__main__':
    unittest.main()
