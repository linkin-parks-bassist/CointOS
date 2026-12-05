"""Parentage authorizes child reads without a second provider-policy gate."""
import json
import tempfile
import unittest
from unittest.mock import patch
from cointos import service, storage as dbs


class ChildAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_authorized_managed_parent_reads_result_and_selected_transcript(self):
        for location, provider in (('local', None), ('hosted', 'github-copilot'), ('hosted', 'openai')):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as tmp:
                svc = {'root': dbs.initialize(tmp), 'config': {}}
                # Managed credential actors intentionally carry no locality/provider.
                actor = {'identity': 'parent', 'execution': 'parent-exec', 'ephemeral': False}
                with dbs.transaction(svc['root']) as db:
                    dbs.put(db, 'identities', 'parent', {'id': 'parent', 'instance': 'parent-exec',
                            'state': 'active', 'backend_location': location, 'provider': provider,
                            'station': 'desk', 'definition': {}})
                    dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': tmp,
                            'allowed_providers': ['local', 'github-copilot']})
                    dbs.put(db, 'ephemera', 'child', {'id': 'child', 'parent': 'parent',
                            'station': 'desk', 'options': {}, 'result': 'Generated verified result.'})
                async def runtime(_svc, path, body=None):
                    if path.endswith('/transcript'):
                        return {'messages': [{'role': 'user', 'content': 'Generated task'},
                                             {'role': 'assistant', 'content': 'Generated result'}]}
                    return {'instance': {'id': path.split('/')[1]}, 'phase': 'idle',
                            'requests': [], 'revision': 1}
                with patch.object(service, 'runtime', runtime):
                    result = await service.tool(svc, actor, 'ephemeral_status', {'id': 'child', 'include_result': True})
                    self.assertEqual(result['result'], 'Generated verified result.')
                    transcript = await service.tool(svc, actor, 'read_transcript', {'id': 'child', 'index': -1})
                    self.assertIn('Generated result', json.dumps(transcript))
                    self.assertNotIn('Generated task', json.dumps(transcript))
                    with self.assertRaisesRegex(ValueError, 'selection|index|span'):
                        await service.tool(svc, actor, 'read_transcript', {'id': 'child'})

    async def test_nested_parent_can_read_its_child_and_unrelated_callers_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = {'root': dbs.initialize(tmp), 'config': {}}
            actor = {'identity': 'parent', 'execution': 'nested', 'ephemeral': True}
            with dbs.transaction(svc['root']) as db:
                dbs.put(db, 'identities', 'parent', {'id': 'parent', 'instance': 'parent-exec',
                        'state': 'active', 'backend_location': 'local', 'station': 'desk', 'definition': {}})
                dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': tmp,
                        'allowed_providers': ['local', 'github-copilot']})
                dbs.put(db, 'ephemera', 'nested', {'id': 'nested', 'parent': 'parent', 'station': 'desk',
                        'backend_location': 'hosted', 'provider': 'openai', 'state': 'running', 'options': {}})
                dbs.put(db, 'ephemera', 'child', {'id': 'child', 'parent': 'parent', 'parent_job': 'nested',
                        'station': 'desk', 'options': {}})
                dbs.put(db, 'ephemera', 'unrelated', {'id': 'unrelated', 'parent': 'someone-else',
                        'station': 'desk', 'options': {}})
            async def runtime(_svc, path, body=None):
                if path.endswith('/transcript'):
                    return {'messages': [{'role': 'user', 'content': 'Generated task'}, {'role': 'assistant', 'content': 'Generated result'}]}
                return {'instance': {'id': path.split('/')[1]}, 'phase': 'running', 'requests': [], 'revision': 1}
            with patch.object(service, 'runtime', runtime):
                for name, arguments in (('ephemeral_status', {'include_result': True}),
                                         ('read_transcript', {'index': -1})):
                    await service.tool(svc, actor, name, {'id': 'child', **arguments})
                    with self.assertRaisesRegex(ValueError, 'another identity'):
                        await service.tool(svc, actor, name, {'id': 'unrelated', **arguments})
