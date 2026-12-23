"""Tests for the configurable persistent-agent local admission property."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cointos import service, storage as dbs


class LocalAgentPropertyTests(unittest.IsolatedAsyncioTestCase):
    async def test_configure_persists_definition_and_agent_config_and_updates_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            folder = root / 'identities' / 'alice'
            folder.mkdir(parents=True)
            (folder / 'agent.json').write_text(json.dumps({'id': 'alice', 'context': 'persona'}) + '\n')
            with dbs.transaction(root) as db:
                dbs.put(db, 'identities', 'alice', {
                    'id': 'alice', 'state': 'active', 'instance': 'event_alice',
                    'definition': {'id': 'alice', 'context': 'persona'},
                })
            svc = {'root': root}
            runtime = mock.AsyncMock(return_value={})
            with mock.patch.object(service, 'runtime', runtime):
                result = await service.configure_local_agent(svc, 'alice', {'local_agent_exempt': True})
            self.assertEqual(result, {'ok': True, 'id': 'alice', 'local_agent_exempt': True})
            with dbs.transaction(root) as db:
                identity = dbs.require(db, 'identities', 'alice')
            self.assertTrue(identity['definition']['local_agent_exempt'])
            config = json.loads((folder / 'agent.json').read_text())
            self.assertTrue(config['local_agent_exempt'])
            runtime.assert_awaited_once_with(
                svc, 'instances/event_alice/configuration', {'local_agent_exempt': True}
            )

    async def test_configure_rejects_bad_payloads_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'identities', 'alice', {
                    'id': 'alice', 'state': 'active', 'instance': 'event_alice',
                    'definition': {'id': 'alice'},
                })
            svc = {'root': root}
            for body in ({}, {'local_agent_exempt': 'yes'}, {'local_agent_exempt': True, 'extra': 1}):
                with self.assertRaises(ValueError):
                    await service.configure_local_agent(svc, 'alice', body)
            with dbs.transaction(root) as db:
                identity = dbs.require(db, 'identities', 'alice')
            self.assertNotIn('local_agent_exempt', identity['definition'])


if __name__ == '__main__':
    unittest.main()
