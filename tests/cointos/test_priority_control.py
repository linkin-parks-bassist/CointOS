"""Tests for runtime priority visibility and switchable set_priority control."""
import json
import tempfile
import unittest
from unittest import mock
from cointos import context, service, storage as dbs


class PriorityControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        self.svc = {'root': self.root, 'config': {'allow_agent_priority_control': True}}
        self.runtime_instances = {
            'exec_coin': {'id': 'exec_coin', 'state': 'running', 'priority': 1000},
            'job_child': {'id': 'job_child', 'state': 'running', 'priority': 10},
            'job_other': {'id': 'job_other', 'state': 'running', 'priority': 10},
        }
        self.config_calls = []
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': self.temp.name})
            dbs.put(db, 'identities', 'coin', {
                'id': 'coin', 'instance': 'exec_coin', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local',
                'definition': {'id': 'coin', 'priority': 1000},
            })
            dbs.put(db, 'identities', 'other', {
                'id': 'other', 'instance': 'exec_other', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local', 'definition': {'id': 'other'},
            })
            dbs.put(db, 'actors', 'exec_coin', {'execution': 'exec_coin', 'identity': 'coin', 'ephemeral': False})
            dbs.put(db, 'actors', 'job_child', {'execution': 'job_child', 'identity': 'coin', 'ephemeral': True})
            dbs.put(db, 'ephemera', 'job_child', {
                'id': 'job_child', 'name': 'Scout', 'parent': 'coin', 'origin': 'job_child',
                'station': 'st', 'state': 'running', 'backend': 'local',
                'options': {'priority': 10, 'agent_tools': ['*']},
            })
            dbs.put(db, 'ephemera', 'job_other', {
                'id': 'job_other', 'name': 'Foreign', 'parent': 'other', 'origin': 'job_other',
                'station': 'st', 'state': 'running', 'backend': 'local',
                'options': {'priority': 10, 'agent_tools': ['*']},
            })
        self.parent_actor = {'execution': 'exec_coin', 'identity': 'coin', 'ephemeral': False}
        self.child_actor = {'execution': 'job_child', 'identity': 'coin', 'ephemeral': True}

    def _materialize(self, identity_id, config):
        folder = self.root / 'identities' / identity_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'agent.json').write_text(json.dumps(config, indent=2) + '\n')
        return folder / 'agent.json'

    async def _fake_runtime(self, _svc, path, body=None):
        parts = path.split('/')
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'status':
            inst = self.runtime_instances[parts[1]]
            return {'instance': dict(inst), 'phase': inst['state'], 'revision': 1, 'requests': []}
        if len(parts) == 3 and parts[0] == 'instances' and parts[2] == 'configuration':
            self.config_calls.append((parts[1], dict(body)))
            self.runtime_instances[parts[1]].update(body)
            return {'ok': True}
        return {}

    async def test_visibility_and_runtime_priority_control_for_self_and_owned_child(self):
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            info = await service.tool(self.svc, self.parent_actor, 'session_info', {})
            self.assertEqual(info['priority'], 1000)
            self.assertNotIn('weight', info)
            self.assertTrue(info['priority_control_enabled'])

            listed = await service.tool(self.svc, self.parent_actor, 'list_ephemera', {})
            self.assertEqual(len(listed['ephemera']), 1)
            self.assertEqual(listed['ephemera'][0]['priority'], 10)
            self.assertNotIn('weight', listed['ephemera'][0])

            status = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'Scout'})
            self.assertEqual(status['priority'], 10)
            self.assertNotIn('weight', status)

            # Parent updates its own child's priority.
            res = await service.tool(self.svc, self.parent_actor, 'set_priority', {
                'id': 'Scout', 'priority': 250,
            })
            self.assertTrue(res['ok'])
            self.assertEqual(res['id'], 'job_child')
            self.assertEqual(res['priority'], 250.0)
            self.assertNotIn('weight', res)

            # Parent updates its own priority.
            res_self = await service.tool(self.svc, self.parent_actor, 'set_priority', {'priority': 500})
            self.assertEqual(res_self['id'], 'exec_coin')
            self.assertEqual(res_self['priority'], 500.0)

            # Child updates its own priority.
            res_child = await service.tool(self.svc, self.child_actor, 'set_priority', {'priority': 400})
            self.assertEqual(res_child['id'], 'job_child')
            self.assertEqual(res_child['priority'], 400.0)

            # Visibility reflects updated runtime values.
            status2 = await service.tool(self.svc, self.parent_actor, 'ephemeral_status', {'id': 'job_child'})
            self.assertEqual(status2['priority'], 400.0)

            # Deprecated weight argument is rejected with no compatibility alias.
            with self.assertRaisesRegex(ValueError, 'weight is no longer supported'):
                await service.tool(self.svc, self.parent_actor, 'set_priority', {'priority': 100, 'weight': 100})

            # Non-positive priority is rejected.
            with self.assertRaises(ValueError):
                await service.tool(self.svc, self.parent_actor, 'set_priority', {'priority': 0})

            # Cannot touch another identity's child.
            with self.assertRaises(ValueError):
                await service.tool(self.svc, self.parent_actor, 'set_priority', {'id': 'job_other', 'priority': 50})

    async def test_persistent_priority_change_materializes_the_binding(self):
        binding = {'id': 'coin', 'priority': 1000}
        path = self._materialize('coin', binding)
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            await service.tool(self.svc, self.parent_actor, 'set_priority', {'priority': 2000})
        config = json.loads(path.read_text())
        self.assertEqual(config['priority'], 2000.0)
        self.assertNotIn('weight', config)
        excluded = set(context.POLICY_FIELDS) | set(context.NON_DURABLE_FIELDS)
        expected = {key: value for key, value in binding.items() if key not in excluded}
        actual = {key: value for key, value in config.items() if key not in excluded}
        self.assertEqual(actual, expected)

    async def test_operator_switch_disables_set_priority_and_hides_from_catalog(self):
        self.svc['config']['allow_agent_priority_control'] = False
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            info = await service.tool(self.svc, self.parent_actor, 'session_info', {})
            self.assertFalse(info['priority_control_enabled'])
            self.assertEqual(info['priority'], 1000)

            catalog = await service.tool(self.svc, self.parent_actor, 'catalog', {})
            self.assertNotIn('set_priority', {item['name'] for item in catalog})

            with self.assertRaisesRegex(ValueError, 'not granted|disabled'):
                await service.tool(self.svc, self.parent_actor, 'set_priority', {'priority': 3})


if __name__ == '__main__':
    unittest.main()
