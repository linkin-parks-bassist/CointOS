import asyncio
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from cointos import external_sessions, scheduled_ephemera, service, storage


class ExternalListingTests(unittest.TestCase):
    def test_list_only_active_external_sessions_in_id_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            with storage.transaction(root) as db:
                for key, driver, state in [('b', 'external', 'active'), ('c', 'native', 'active'),
                                           ('a', 'external', 'active'), ('d', 'external', 'complete')]:
                    row = dict(id=key, driver=driver, state=state, ppid=ord(key))
                    db.execute("INSERT INTO objects VALUES ('ephemera',?,?)", (key, json.dumps(row)))
            with mock.patch.object(storage, 'objects', side_effect=AssertionError('full listing')):
                rows = external_sessions.list_active(root)
            self.assertEqual([row['id'] for row in rows], ['a', 'b'])


def _fake_runtime():
    instances = {}

    async def runtime(svc, path, body=None, method=None):
        if path.split('?', 1)[0] == 'backends':
            return {
                'local-default': {'location': 'local', 'model': 'test-local', 'default': True},
                'reserved-local': {'location': 'local', 'model': 'test-local'},
                'other-local': {'location': 'local', 'model': 'other-model'},
                'hidden-hosted': {'location': 'hosted', 'provider': 'hidden-provider'},
                'go': {'location': 'hosted', 'provider': 'opencode-go', 'model': 'test-hosted'},
            }
        if path == 'backends/budget':
            raise OSError('budget service unavailable')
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
                    'result': inst.get('result'),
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
    def test_managed_interactive_child_can_create_timer_and_wait_without_identity_row(self):
        from cointos import event_resources, sources
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            storage.initialize(root)
            svc={'root':root,'config':{}}
            actor={'identity':'__interactive__','execution':'child','ephemeral':True}
            identity={'id':'__interactive__','publish':['*'],'definition':{}}
            binding={'directory':tmp}
            with storage.transaction(root) as db:
                storage.put(db,'stations','station',{'id':'station',**binding})
                storage.put(db,'ephemera','child',{'id':'child','origin':'child','parent':'__interactive__',
                    'station':'station','backend_location':'hosted','provider':'openai'})
                storage.put(db,'ephemera','sibling',{'id':'sibling','parent':'__interactive__'})
            catalog=asyncio.run(service._tool(svc,actor,'catalog',{}))
            names={item['name'] for item in catalog}
            self.assertTrue({'create_stream','configure_source','subscribe_events'} <= names)
            self.assertNotIn('wait_for_events', names)
            self.assertFalse({'schedule_event','schedules','cancel_schedule'} & names)
            event_resources.manage(svc,actor,identity,binding,'create_stream',{'id':'child.wake'})
            event_resources.manage(svc,actor,identity,binding,'configure_source',
                {'id':'child.timer','kind':'timer','stream':'child.wake','every_seconds':60})
            subscriptions=service.event_subscriptions(svc,actor,{'streams':['child.wake']})
            self.assertEqual(subscriptions[0]['execution'],'child')
            self.assertEqual(subscriptions[0]['target'],'__interactive__')
            self.assertEqual(len(service.event_subscriptions(svc,actor,{})),1)
            with storage.connect(root) as db:
                self.assertIsNone(storage.get(db,'identities','__interactive__'))
                source=storage.require(db,'sources','child.timer')
                self.assertEqual(source['owner'],'child')
            observations,_=sources.poll(source,None,1000)
            # Timer baseline and deadline survive reconstruction through ordinary sources.
            if not observations:
                _,cursor=sources.poll(source,None,1000)
                observations,_=sources.poll(source,cursor,1061)
            self.assertTrue(observations)
            other={**actor,'execution':'sibling'}
            self.assertEqual(event_resources.manage(svc,other,identity,binding,'list_sources',{}),[])
            with self.assertRaises(ValueError):
                event_resources.manage(svc,other,identity,binding,'remove_source',{'id':'child.timer'})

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
                    'require_explicit_spawn_backend': True,
                    'spawn_reserved_backends': ['reserved-local'],
                    'spawn_local_backend': 'local-default',
                    'spawn_excluded_providers': ['hidden-provider'],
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
            with storage.transaction(root) as db:
                session = storage.require(db, 'ephemera', sender)
                session['station'] = 'registered-station'
                storage.put(db, 'ephemera', sender, session)
                storage.put(db, 'stations', 'registered-station', {'id': 'registered-station', 'directory': str(root)})


            fake_rt, instances = _fake_runtime()
            orig_runtime = service.runtime
            service.runtime = fake_rt
            try:
                async def run():
                    for backend in (None, 'auto', 'local_default', 'hosted_default'):
                        with self.assertRaisesRegex(ValueError, 'choose an exact backend ID'):
                            await service.tool(svc, ext_actor, 'spawn_ephemeral',
                                               {'text': 'Inspect the repo', 'backend': backend})
                    rows = await service.tool(svc, ext_actor, 'list_backends', {})
                    self.assertEqual({row['id'] for row in rows}, {'local-default', 'go'})
                    with self.assertRaisesRegex(ValueError, 'reserved for existing executions'):
                        await service.tool(svc, ext_actor, 'spawn_ephemeral',
                                           {'text': 'Inspect the repo', 'backend': 'reserved-local'})
                    with self.assertRaisesRegex(ValueError, 'choose an ID from list_backends'):
                        await service.tool(svc, ext_actor, 'spawn_ephemeral',
                                           {'text': 'Inspect the repo', 'backend': 'hidden-hosted'})
                    self.assertFalse(instances)
                    local_options = {'text': 'Inspect the repo', 'backend': 'local-default'}
                    local = await service.tool(svc, ext_actor, 'spawn_ephemeral', local_options)
                    self.assertEqual(local['station'], 'registered-station')
                    view = await service.tool(svc, ext_actor, 'list_backends',
                                              {'station': 'registered-station', 'budget': True, 'detail': True})
                    self.assertEqual(view['station'], 'registered-station')
                    allowance, = view['providers']['opencode-go']['allowances']
                    self.assertEqual(allowance['status'], 'unknown')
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
                    self.assertNotIn('owner_identity', child)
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
                    instances[child_id]['result'] = 'Recorded completion'
                    status = await service.tool(svc, ext_actor, 'ephemeral_status', {'id': child_id})
                    self.assertNotIn('result', status)
                    self.assertEqual(status['result_read'],
                                     {'tool': 'ephemeral_status', 'id': child_id, 'include_result': True})
                    detail = await service.tool(svc, ext_actor, 'ephemeral_status',
                                                {'id': child_id, 'include_result': True})
                    self.assertEqual(detail['result'], 'Recorded completion')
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
