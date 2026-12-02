"""Tests for ephemeral generated names, session titles, list_ephemera, and name-based addressing."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos import service, storage as dbs


class EphemeraNamingAndListingTests(unittest.TestCase):
    def test_spawn_title_name_listing_and_name_addressing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp) / 'events')
            work = Path(tmp) / 'work'
            work.mkdir()
            svc = {
                'root': root,
                'url': 'http://127.0.0.1:4222',
                'config': {'scheduler_url': 'http://127.0.0.1:9999'},
                'token': 't',
                'runtime_token': 'rt',
            }
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(work), 'tools': ['*']})
                dbs.put(db, 'identities', 'alpha', {
                    'id': 'alpha', 'instance': 'inst_alpha', 'station': 'desk',
                    'backend': 'local', 'state': 'active', 'definition': {'id': 'alpha'},
                })
                dbs.put(db, 'identities', 'beta', {
                    'id': 'beta', 'instance': 'inst_beta', 'station': 'desk',
                    'backend': 'local', 'state': 'active', 'definition': {'id': 'beta'},
                })
                dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})

            created_instances = []
            created_ids = {'inst_alpha', 'inst_beta'}
            async def fake_runtime(_service, path, payload=None):
                if path == 'backends':
                    return {'local': {'location': 'local', 'default': True}}
                if path == 'instances' and payload is not None:
                    created_instances.append(payload)
                    created_ids.add(payload['id'])
                    return {'id': payload['id'], 'state': 'running'}
                if path.endswith('/status'):
                    ident = path.split('/')[1]
                    if ident not in created_ids:
                        raise ValueError('HTTP 404: instance not found')
                    return {'phase': 'running', 'revision': 1, 'instance': {'id': ident, 'state': 'running'}, 'requests': []}
                if path.endswith('/inputs'):
                    return {'accepted': True}
                if path.endswith('/transcript'):
                    return {'data': {'messages': [{'role': 'assistant', 'parts': [{'type': 'text', 'text': 'hi'}]}]}}
                if path.endswith('/control'):
                    ident = path.split('/')[1]
                    return {'status': {'phase': 'paused', 'revision': 2, 'instance': {'id': ident, 'state': 'paused'}, 'requests': []}}
                raise ValueError('HTTP 404: ' + path)

            alpha_actor = {'identity': 'alpha', 'execution': 'inst_alpha', 'ephemeral': False}
            beta_actor = {'identity': 'beta', 'execution': 'inst_beta', 'ephemeral': False}

            async def run():
                with patch.object(service, 'runtime', side_effect=fake_runtime):
                    spawned = await service.tool(svc, alpha_actor, 'spawn_ephemeral', {
                        'text': 'Check Rob NDA email',
                        'title': 'Check Rob NDA email',
                    })
                    self.assertTrue(spawned.get('name'))
                    self.assertEqual(spawned.get('title'), 'Check Rob NDA email')
                    self.assertEqual(len(created_instances), 1)
                    self.assertEqual(created_instances[0]['title'], f"{spawned['name']} — Check Rob NDA email")

                    # list_ephemera returns caller-owned children with name + title
                    listed = await service.tool(svc, alpha_actor, 'list_ephemera', {})
                    self.assertEqual(listed['total'], 1)
                    self.assertEqual(listed['ephemera'][0]['id'], spawned['id'])
                    self.assertEqual(listed['ephemera'][0]['name'], spawned['name'])
                    self.assertEqual(listed['ephemera'][0]['title'], 'Check Rob NDA email')

                    # Another identity does not see alpha's child
                    beta_listed = await service.tool(svc, beta_actor, 'list_ephemera', {'state': 'all'})
                    self.assertEqual(beta_listed['total'], 0)

                    # ephemeral_status, read_transcript, send_message, and control_ephemeral accept generated name (case-insensitive)
                    lower_name = spawned['name'].lower()
                    status = await service.tool(svc, alpha_actor, 'ephemeral_status', {'id': lower_name})
                    self.assertEqual(status['id'], spawned['id'])
                    self.assertEqual(status['name'], spawned['name'])

                    transcript = await service.tool(svc, alpha_actor, 'read_transcript', {'id': lower_name, 'format': 'text', 'index': -1})
                    self.assertEqual(transcript['id'], spawned['id'])

                    sent = await service.tool(svc, alpha_actor, 'send_message', {'to': lower_name, 'text': 'ping'})
                    self.assertTrue(sent['accepted'])
                    self.assertEqual(sent['to'], spawned['id'])

                    ctrl = await service.tool(svc, alpha_actor, 'control_ephemeral', {'id': lower_name, 'action': 'pause'})
                    self.assertEqual(ctrl['id'], spawned['id'])

                    # Cross-identity lookup by name is refused
                    with self.assertRaises(KeyError):
                        await service.tool(svc, beta_actor, 'ephemeral_status', {'id': lower_name})

            asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
