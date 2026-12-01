import asyncio
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from cointos import external_sessions, scheduled_ephemera, service, storage


def _fake_runtime():
    instances = {}

    async def runtime(svc, path, body=None, method=None):
        if path == 'backends':
            return {
                'local-default': {'location': 'local', 'model': 'test-local', 'default': True},
                'go': {'location': 'hosted', 'provider': 'github-copilot', 'model': 'test-hosted'},
            }
        if path == 'instances' and body is not None:
            ident = body['id']
            instances[ident] = {
                'id': ident,
                'backend': body['backend'],
                'station': body['station'],
                'phase': 'idle',
                'revision': 1,
                'requests': [],
            }
            return instances[ident]
        if path.startswith('instances/') and path.endswith('/inputs'):
            ident = path.split('/')[1]
            inst = instances[ident]
            inst['requests'].append({'id': body['id'], 'state': 'queued'})
            inst['phase'] = 'running'
            inst['revision'] += 1
            return {'accepted': True}
        if path.startswith('instances/') and path.endswith('/status'):
            ident = path.split('/')[1]
            inst = instances.get(ident)
            if inst is None:
                raise ValueError('HTTP 404: not found')
            return {
                'phase': inst['phase'],
                'revision': inst['revision'],
                'instance': {
                    'id': ident,
                    'station': inst['station'],
                },
                'requests': list(inst['requests']),
            }
        if path.startswith('instances/') and path.endswith('/control'):
            ident = path.split('/')[1]
            inst = instances[ident]
            action = body['action']
            phase_map = {'pause': 'paused', 'resume': 'running', 'stop': 'stopped', 'delete': 'deleted'}
            inst['phase'] = phase_map[action]
            inst['revision'] += 1
            return {
                'status': {
                    'phase': inst['phase'],
                    'revision': inst['revision'],
                    'instance': {'id': ident, 'station': inst['station']},
                    'requests': list(inst['requests']),
                },
            }
        raise ValueError('unexpected runtime path: ' + path)

    return runtime, instances


class ExternalSpawnContractTests(unittest.TestCase):
    def test_external_spawn_honors_configuration_messaging_status_and_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            with storage.transaction(root) as db:
                storage.put(db, 'streams', 'agent.messages', {'id': 'agent.messages', 'recipient_field': 'payload.to'})
            svc = {
                'root': root,
                'url': 'http://127.0.0.1:4222',
                'scheduler_url': 'http://127.0.0.1:4212',
                'runtime_token': 'rt-test',
                'token': 'sec-test',
                'config': {
                    'default_local_backend': 'local-default',
                },
            }
            reg = external_sessions.register(
                svc,
                {
                    'id': 'opencode_ses_ext1',
                    'client': 'opencode',
                    'directory': str(root),
                    'locality': 'hosted',
                    'provider': 'github-copilot',
                },
                lambda s, ident: 'tok-' + ident,
            )
            sender = reg['id']
            with storage.connect(root) as db:
                ext_actor = storage.require(db, 'actors', sender)

            fake_rt, instances = _fake_runtime()
            orig_runtime = service.runtime
            service.runtime = fake_rt
            try:
                async def run():
                    child = await service.tool(
                        svc,
                        ext_actor,
                        'spawn_ephemeral',
                        {
                            'id': 'worker1',
                            'text': 'Inspect the repo',
                            'backend': 'go',
                            'configuration': {
                                'parent_knowledge': 'read',
                                'notify_parent': True,
                                'instructions': 'Stay concise.',
                            },
                        },
                    )
                    self.assertEqual(child['parent'], sender)
                    self.assertEqual(child['owner_identity'], '__interactive__')
                    self.assertEqual(child['parent_knowledge'], 'read')
                    self.assertTrue(child['notify_parent'])

                    child_id = child['id']
                    with storage.connect(root) as db:
                        sub = storage.get(db, 'subscriptions', 'job.lifecycle.' + child_id)
                        self.assertIsNotNone(sub)
                        self.assertEqual(sub['target'], '__interactive__')
                        self.assertEqual(sub['execution'], sender)
                        child_actor = storage.require(db, 'actors', child_id)

                    # Child can send_message back to the external interactive caller.
                    sent = await service.tool(
                        svc,
                        child_actor,
                        'send_message',
                        {'to': sender, 'text': 'hello parent'},
                    )
                    self.assertTrue(sent['accepted'])
                    inbox = await service.tool(svc, ext_actor, 'inbox', {})
                    self.assertTrue(any(ev['payload'].get('text') == 'hello parent' for ev in inbox))

                    # ephemeral_status must not leak COINTOS_TOKEN or raw runtime_status.
                    status = await service.tool(svc, ext_actor, 'ephemeral_status', {'id': child_id})
                    self.assertNotIn('COINTOS_TOKEN', json.dumps(status))
                    self.assertNotIn('runtime_status', status)
                    self.assertEqual(status['parent_knowledge'], 'read')
                    self.assertTrue(status['notify_parent'])

                    # control_ephemeral(stop) must update state so list_identities drops it.
                    stopped = await service.tool(
                        svc, ext_actor, 'control_ephemeral', {'id': child_id, 'action': 'stop'}
                    )
                    self.assertEqual(stopped['state'], 'stopped')
                    listed = await service.tool(svc, ext_actor, 'list_identities', {})
                    listed_ids = {item['id'] for item in listed['ephemera']}
                    self.assertNotIn(child_id, listed_ids)

                asyncio.run(run())
            finally:
                service.runtime = orig_runtime

    def test_spawn_standalone_rejects_unsupported_configuration_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            svc = {'root': root, 'config': {}}
            fake_rt, _ = _fake_runtime()

            async def run():
                with self.assertRaises(ValueError) as ctx:
                    await scheduled_ephemera.spawn_standalone(
                        svc,
                        {
                            'name': 'sched1',
                            'brief': 'run',
                            'backend': 'local-default',
                            'station_id': 'st1',
                            'configuration': {'parent_knowledge': 'read', 'notify_parent': True},
                        },
                        'op1',
                        fake_rt,
                        service.execution,
                        service.station_binding,
                    )
                self.assertIn('parent_knowledge', str(ctx.exception))

            asyncio.run(run())

    def test_wake_viewer_opens_for_interactive_ephemeral_without_identity_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            with storage.transaction(root) as db:
                storage.put(db, 'actors', 'job_ext_1', {
                    'execution': 'job_ext_1', 'identity': '__interactive__', 'ephemeral': True,
                })
                # Viewers open only for live jobs.
                storage.put(db, 'ephemera', 'job_ext_1', {'id': 'job_ext_1', 'parent': '__interactive__', 'state': 'running'})
            svc = {'root': root, 'config': {'viewer_profile': 'cointel'}}
            launched = []

            async def fake_exec(*cmd, **kwargs):
                launched.append(cmd)
                class _Proc:
                    returncode = 0
                    async def communicate(self):
                        return b'', b''
                return _Proc()

            async def run():
                orig = asyncio.create_subprocess_exec
                asyncio.create_subprocess_exec = fake_exec
                try:
                    service.wake_viewer(svc, {'kind': 'request.running', 'owner': 'job_ext_1'})
                    self.assertIn('job_ext_1', svc['viewer_tasks'])
                    await svc['viewer_tasks']['job_ext_1']
                finally:
                    asyncio.create_subprocess_exec = orig
                self.assertEqual(len(launched), 1)
                self.assertIn('--job', launched[0])
                self.assertIn('job_ext_1', launched[0])
                with storage.connect(root) as db:
                    status = storage.get(db, 'service_status', 'viewer.job_ext_1')
                self.assertIsNotNone(status)
                self.assertTrue(status['ok'])

            asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
