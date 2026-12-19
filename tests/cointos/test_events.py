import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
from aiohttp import ClientSession, web
from cointos import service, sources, knowledge, storage as dbs, backend_access

pytestmark = pytest.mark.usefixtures('event_connections')


def seed_global_procedure(root):
    """Generated shared trees need the same public bootstrap as normal KT info."""
    procedure=Path(root)/'how/to/use/knowledgetrees.md'
    procedure.parent.mkdir(parents=True,exist_ok=True)
    procedure.write_bytes(Path(knowledge.__file__).with_name('knowledge_bootstrap.md').read_bytes())


async def start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    return runner, 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])


class Sources(unittest.TestCase):
    def test_file_create_modify_delete_and_persistent_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {'path': directory, 'glob': '*.txt'}
            events, cursor = sources.files(config, None, 0)
            self.assertEqual(events, [])
            target = Path(directory) / 'fixture.txt'
            target.write_text('one')
            events, cursor = sources.files(config, cursor, 1)
            self.assertEqual(events[0]['type'], 'file.created')
            target.write_text('two')
            events, cursor = sources.files(config, cursor, 2)
            self.assertEqual(events[0]['type'], 'file.modified')
            target.unlink()
            events, cursor = sources.files(config, cursor, 3)
            self.assertEqual(events[0]['type'], 'file.deleted')
            self.assertEqual(sources.files(config, cursor, 4)[0], [])

    def test_repeating_deadline_catchup_and_unknown_timezone(self):
        events, cursor = sources.timer({'every_seconds': 10}, None, 100)
        self.assertEqual(events, [])
        events, cursor = sources.timer({'every_seconds': 10}, cursor, 135)
        self.assertEqual([item['payload']['scheduled_at'] for item in events], [110, 120, 130])
        self.assertEqual(cursor['next'], 140)
        event, cursor = sources.timer({'at': '2026-01-01T00:00:00Z'}, None, 2000000000)
        self.assertEqual(len(event), 1)
        self.assertEqual(sources.timer({'at': '2026-01-01T00:00:00Z'}, cursor, 2000000001)[0], [])
        with self.assertRaises(ValueError):
            sources.parse_at('2026-01-01T10:00:00')
        for interval in (0, -1, float('nan'), float('inf'), True):
            with self.assertRaises(ValueError):
                sources.timer({'every_seconds': interval}, None, 100)
        daily = {'daily': '09:00', 'timezone': 'Australia/Sydney'}
        events, cursor = sources.timer(daily, None, 1795500000)
        self.assertGreater(cursor['next'], 1795500000)

    def test_machine_start_event_reuses_boot_identity(self):
        events, cursor = sources.startup({}, None, 1)
        self.assertEqual(events[0]['type'], 'machine.started')
        self.assertEqual(sources.startup({}, cursor, 2)[0], [])


class Events(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        global_tree = self.root / 'global/.knowledge'
        global_tree.mkdir(parents=True)
        seed_global_procedure(global_tree)
        self.instances = {}
        self.requests = {}
        self.runtime_calls = []
        self.runtime_events = []
        self.transcripts = {}
        self.fail_after_accept = False
        self.backends={'fixture':{'location':'local'}}
        async def runtime(request):
            self.assertEqual(request.headers.get('Authorization'), 'Bearer runtime-fixture')
            path = request.path.strip('/').split('/')
            body = await request.json() if request.can_read_body else None
            self.runtime_calls.append((request.method, path, body))
            if path == ['events']:
                return web.json_response(self.runtime_events)
            if len(path) == 2 and path[0] == 'instances':
                return web.json_response(self.instances[path[1]])
            if path == ['backends']:
                return web.json_response(self.backends)
            if path == ['capabilities']:
                return web.json_response({'context_versions': [1], 'execution_protocol':2, 'input_modes':['inject','queue'],'execution_status_versions':[1],'control_protocol':1})
            if path == ['instances']:
                old = self.instances.get(body['id'])
                if old and old != body:
                    return web.json_response({'error': 'different instance settings'}, status=400)
                self.instances[body['id']] = body
                return web.json_response(body)
            if len(path)==3 and path[2] in ('status','control'):
                if path[1] not in self.instances:
                    return web.json_response({'error':'not found'},status=404)
                instance=self.instances[path[1]]
                if path[2]=='control':
                    action=body['action']
                    instance['state']={'pause':'paused','resume':('exhausted' if instance.get('exhausted') else 'idle'),'stop':'stopped','delete':'deleted','wait':'idle','complete':'complete'}[action]
                    if action=='wait':instance['awaiting_event']=True
                    if action=='complete':instance['result']=body['result']
                    if action in ('stop','delete','complete'):
                        for item in self.requests.get(path[1],{}).values():
                            if item['state'] in ('running','queued'):item['state']='cancelled'
                from cointos_scheduler.execution_status import derive_phase
                requests=list(self.requests.get(path[1],{}).values())
                observed={'instance':instance,'requests':requests,'revision':len(self.runtime_calls),'phase':derive_phase(instance,requests)}
                return web.json_response({'command':body['id'],'status':observed} if body is not None else observed)
            if len(path) == 3 and path[2] == 'transcript':
                return web.json_response(self.transcripts.get(path[1], {'format':'opencode.projected.v1','data':{'info':{'id':'generated'},'messages':[]}}))
            if len(path) == 3 and path[2] in ('requests', 'inputs'):
                if body is None:
                    return web.json_response(list(self.requests.get(path[1], {}).values()))
                self.instances[path[1]]['awaiting_event']=False
                records = self.requests.setdefault(path[1], {})
                records.setdefault(body['id'], {**body, 'state': 'queued'})
                if self.fail_after_accept:
                    self.fail_after_accept = False
                    return web.json_response({'error': 'lost receipt after acceptance'}, status=503)
                return web.json_response(records[body['id']])
            if len(path) == 3 and path[2] == 'events':
                return web.json_response([])
            return web.json_response({'ok': True})
        runtime_app = web.Application()
        runtime_app.router.add_route('*', '/{tail:.*}', runtime)
        self.runtime_runner, scheduler_url = await start(runtime_app)
        self.addAsyncCleanup(self.runtime_runner.cleanup)
        token_path = self.root / 'runtime-token'
        token_path.write_text('runtime-fixture')
        self.app = service.application(self.root / 'state', {'scheduler_url': scheduler_url,
            'scheduler_token_file': str(token_path), 'global_tree': str(global_tree), 'poll_seconds': 999}, 'http://placeholder')
        self.runner, self.url = await start(self.app)
        self.app['service']['url'] = self.url
        self.app['service']['task'].cancel()
        await asyncio.gather(self.app['service']['task'],return_exceptions=True)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}
        def private(directory):
            path = directory / '.knowledge'
            path.mkdir(parents=True, exist_ok=True)
            return path
        self.patch = patch.object(service, 'init_knowledge', side_effect=private)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        await self.post('/stations', {'id': 'desk', 'directory': str(self.work), 'tools': ['read']})
        await self.post('/streams', {'id': 'files'})
        await self.post('/streams', {'id': 'findings'})
        for identity in ('librarian', 'planner'):
            await self.post('/identities', {'id': identity, 'station': 'desk', 'backend': 'fixture', 'context': identity + ' identity'})

    async def post(self, path, body, headers=None, status=200):
        async with self.http.post(self.url + path, json=body, headers=headers or self.headers) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            return result

    async def get(self, path):
        async with self.http.get(self.url + path, headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            return await response.json()

    async def start_wait(self, body, headers, child):
        async def lifecycle(*args, **kwargs):
            while True:
                await asyncio.sleep(.001)
                yield {'kind':'generated.status.changed'}
        patcher=patch.object(service.runtime_feed,'iter_lifecycle_events',new=lifecycle)
        patcher.start();self.addCleanup(patcher.stop)
        task=asyncio.create_task(self.post('/tools/wait_for_events',body,headers))
        self.addAsyncCleanup(self.cancel_wait,task)
        for _ in range(1000):
            if self.instances[child].get('awaiting_event'):return task
            await asyncio.sleep(.001)
        self.fail('wait was not registered')

    async def cancel_wait(self, task):
        task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def admit_wait(self, task, child):
        for request in self.requests[child].values():
            if request['state']=='queued':request.update(state='running',admitted_at=1)
        await asyncio.wait_for(task,1)

    def actor_headers(self, identity):
        instance = service.execution(self.app['service'], 'identity:' + identity)
        return {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], instance)}

    async def test_addressed_input_preserves_canonical_backend_policy(self):
        state = self.app['service']
        providers = ['github-copilot', 'local']
        with dbs.transaction(state['root']) as db:
            backend_access.set_policy(db, 'planner', ['local'])
            backend_access.set_policy(db, 'librarian', providers)
        message = {'id': 'generated-local-message', 'to': 'librarian', 'text': 'Generated fixture'}
        result = await self.post('/tools/send_message', message, self.actor_headers('planner'))
        await self.post('/tick', {})
        with dbs.connect(state['root']) as db:
            self.assertEqual(dbs.require(db, 'backend_policies', 'librarian')['providers'], providers)
            self.assertEqual(dbs.require(db, 'event_labels', result['id'])['allowed_providers'], ['local'])
            self.assertEqual(db.execute('SELECT status FROM deliveries WHERE event=?', (result['id'],)).fetchone()[0], 'accepted')

    async def test_plain_message_subscription_reuses_persistent_inbox(self):
        headers=self.actor_headers('librarian')
        canonical='messages.librarian'
        filters={'payload.to':'librarian'}
        legacy='events.'+dbs.digest([service.execution(self.app['service'],'identity:librarian'),
                                     'agent.messages',None,filters])
        root=self.app['service']['root']
        with dbs.transaction(root) as db:
            dbs.put(db,'subscriptions',legacy,{'id':legacy,'target':'librarian','stream':'agent.messages',
                                               'equals':filters,'enabled':False})
        for options in ({},{'type':'message.sent','equals':filters},{}):
            result=await self.post('/tools/subscribe_events',{'streams':['agent.messages'],**options},headers)
            self.assertEqual([s['id'] for s in result['subscriptions']],[canonical])
        event=await self.post('/tools/send_message',{'to':'librarian','text':'Generated inbox check'},
                              self.actor_headers('planner'))
        await self.post('/tick',{})
        with contextlib.closing(dbs.connect(root)) as db:
            rows=db.execute('SELECT subscription,status FROM deliveries WHERE event=?',(event['id'],))
            self.assertEqual([tuple(row) for row in rows],[(canonical,'accepted')])
            self.assertFalse(dbs.require(db,'subscriptions',legacy)['enabled'])
        await self.post('/tools/subscribe_events',{'streams':['agent.messages'],'require_ack':True},headers,status=400)
        await self.post('/tools/unsubscribe_events',{'streams':['agent.messages']},headers)
        ack=await self.post('/tools/subscribe_events',{'streams':['agent.messages'],'require_ack':True},headers)
        self.assertNotEqual(ack['subscriptions'][0]['id'],canonical)
        with contextlib.closing(dbs.connect(root)) as db:
            self.assertFalse(dbs.require(db,'subscriptions',canonical).get('require_ack'))
            self.assertFalse(dbs.require(db,'subscriptions',canonical)['enabled'])

    async def test_wildcard_subscribe_reuses_existing_filtered_inbox_subscription(self):
        headers=self.actor_headers('librarian')
        root=self.app['service']['root']
        with dbs.transaction(root) as db:
            dbs.put(db,'streams','telegram.librarian.inbox',{'id':'telegram.librarian.inbox'})
            dbs.put(db,'subscriptions','librarian.inbox',{
                'id':'librarian.inbox','stream':'telegram.librarian.inbox','target':'librarian',
                'equals':{'payload.route':'bound'},'enabled':True,
            })
        result=await self.post('/tools/subscribe_events',{'streams':['telegram.librarian.inbox']},headers)
        self.assertEqual([s['id'] for s in result['subscriptions']],['librarian.inbox'])
        with contextlib.closing(dbs.connect(root)) as db:
            subs=[s for s in dbs.objects(db,'subscriptions') if s.get('stream')=='telegram.librarian.inbox']
            self.assertEqual([s['id'] for s in subs],['librarian.inbox'])
            self.assertEqual(subs[0]['equals'],{'payload.route':'bound'})

    @pytest.mark.usefixtures('persona_only')
    async def test_public_contacts_roundtrip_restricted_senders_and_preserve_other_data(self):
        from cointos import disclosure, external_sessions
        self.backends['hosted'] = {'location': 'hosted', 'provider': 'openai'}
        for target in ('environment-reporter', 'knowledgetrees-maintainer', 'ordinary-hosted'):
            await self.post('/identities', {'id': target, 'station': 'desk', 'backend': 'hosted', 'context': target})
        contacts = ['environment-reporter', 'knowledgetrees-maintainer']
        async with self.http.patch(self.url + '/streams/agent.messages',
                json={'public_contacts': contacts}, headers=self.headers) as response:
            self.assertEqual(response.status, 200, await response.text())
        with dbs.transaction(self.app['service']['root']) as db:
            sender = dbs.require(db, 'identities', 'planner')
            backend_access.set_policy(db, 'planner', ['local'])
            dbs.put(db, 'identities', 'planner', sender)
            private = service.publish_tx(db, 'files', 'private', {'secret': 'generated-private-marker'},
                                         'planner', 'private-before-report')
        for policy in (['local'], ['local', 'github-copilot']):
            with dbs.transaction(self.app['service']['root']) as db:
                backend_access.set_policy(db, 'planner', policy)
                dbs.put(db, 'identities', 'planner', sender)
            for target in contacts:
                text = 'Generated environment pain point: report tool is awkward'
                report = await self.post('/tools/send_message', {'to': target, 'text': text,
                    'reply_to': private['id'], 'id': target + '-report-' + str(len(policy))}, self.actor_headers('planner'))
                replay = await self.post('/tools/send_message', {'to': target, 'text': text,
                    'reply_to': private['id'], 'id': target + '-report-' + str(len(policy))}, self.actor_headers('planner'))
                self.assertEqual(report['id'], replay['id'])
                await self.post('/tick', {})
                inbox = await self.post('/tools/inbox', {}, self.actor_headers(target))
                self.assertIn(report['id'], [e['id'] for e in inbox])
                instance = service.execution(self.app['service'], 'identity:' + target)
                packet = next(r for r in self.requests[instance].values() if text in r['text'])
                self.assertNotIn('generated-private-marker', json.dumps(packet))
                reply = await self.post('/tools/send_message', {'to': 'planner', 'text': 'Report received',
                    'reply_to': report['id']}, self.actor_headers(target))
                returned = await self.post('/tools/inbox', {}, self.actor_headers('planner'))
                self.assertIn(reply['id'], [e['id'] for e in returned])
        await self.post('/tools/send_message', {'to': 'ordinary-hosted', 'text': 'still restricted'},
                        self.actor_headers('planner'), status=400)
        with dbs.connect(self.app['service']['root']) as db:
            self.assertFalse(disclosure.readable(db, private, 'hosted', 'openai'))
            self.assertEqual(dbs.require(db, 'backend_policies', 'planner')['providers'], ['github-copilot', 'local'])
            for target in contacts:
                self.assertIsNone(dbs.require(db, 'identities', target).get('allowed_providers'))
        # External local sessions share the same publication and label authority.
        reg = external_sessions.register(self.app['service'], {'id': 'local-contact-check',
            'directory': str(self.work), 'locality': 'local', 'provider': 'local'}, service.tool_token)
        with dbs.transaction(self.app['service']['root']) as db:
            job = dbs.require(db, 'ephemera', reg['id'])
            dbs.put(db, 'stations', 'external-local', {'id': 'external-local', 'directory': str(self.work),
                                                    'allowed_providers': ['local']})
            job['station'] = 'external-local'
            dbs.put(db, 'ephemera', reg['id'], job)
        ext_headers = {'Authorization': 'Bearer ' + reg['token']}
        for target in contacts:
            report = await self.post('/tools/send_message', {'to': target, 'text': 'external local report'}, ext_headers)
            await self.post('/tools/send_message', {'to': reg['id'], 'text': 'external reply',
                                                  'reply_to': report['id']}, self.actor_headers(target))
        self.assertEqual(len(await self.post('/tools/inbox', {}, ext_headers)), 2)
        child = await self.post('/tools/spawn_ephemeral', {'text': 'generated contact verification',
            'backend': 'fixture', 'id': 'public-contact-child'}, self.actor_headers('planner'))
        child_headers = {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], child['id'])}
        for target in contacts:
            report = await self.post('/tools/send_message', {'to': target, 'text': 'local child report'}, child_headers)
            await self.post('/tools/send_message', {'to': child['id'], 'text': 'local child reply',
                                                  'reply_to': report['id']}, self.actor_headers(target))
        self.assertEqual(len(await self.post('/tools/inbox', {}, child_headers)), 2)
        await self.post('/tools/emit_event', {'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': contacts[0], 'text': 'report', 'context': 'generated-private-marker'}},
            self.actor_headers('planner'), status=400)

    async def test_public_contacts_available_to_narrow_and_sandboxed_agents(self):
        self.backends['hosted'] = {'location': 'hosted', 'provider': 'openai'}
        await self.post('/identities', {'id': 'maintainer', 'station': 'desk', 'backend': 'hosted', 'context': 'maintainer'})
        async with self.http.patch(self.url + '/streams/agent.messages',
                json={'public_contacts': ['maintainer']}, headers=self.headers) as response:
            self.assertEqual(response.status, 200, await response.text())
        with dbs.transaction(self.app['service']['root']) as db:
            sender = dbs.require(db, 'identities', 'planner')
            sender['definition']['agent_tools'] = []
            backend_access.set_policy(db, 'planner', ['local'])
            dbs.put(db, 'identities', 'planner', sender)
            station = dbs.require(db, 'stations', 'desk')
            station['sandbox'] = {'mode': 'bwrap-airgap', 'allowed_peers': [], 'allow_mcp': ['cointos']}
            dbs.put(db, 'stations', 'desk', station)
        # Runtime's station binding is the authoritative live confinement view.
        self.instances[sender['instance']]['station']['sandbox'] = station['sandbox']
        # The maintainer itself is unsandboxed.
        with dbs.transaction(self.app['service']['root']) as db:
            host = {**station, 'id': 'host'}
            host.pop('sandbox')
            dbs.put(db, 'stations', 'host', host)
            target = dbs.require(db, 'identities', 'maintainer')
            target['station'] = 'host'
            dbs.put(db, 'identities', 'maintainer', target)
        catalog = await self.post('/tools/catalog', {}, self.actor_headers('planner'))
        self.assertTrue({'send_message', 'inbox', 'list_identities'} <= {t['name'] for t in catalog})
        visible = await self.post('/tools/list_identities', {}, self.actor_headers('planner'))
        self.assertEqual([x['id'] for x in visible['identities']], ['maintainer'])
        report = await self.post('/tools/send_message', {'to': 'maintainer', 'text': 'sandbox report'}, self.actor_headers('planner'))
        await self.post('/tools/send_message', {'to': 'planner', 'text': 'uncorrelated reply'},
                        self.actor_headers('maintainer'), status=400)
        await self.post('/tools/send_message', {'to': 'planner', 'text': 'sandbox reply', 'reply_to': report['id']}, self.actor_headers('maintainer'))
        self.assertEqual(len(await self.post('/tools/inbox', {}, self.actor_headers('planner'))), 1)
        await self.post('/tools/send_message', {'to': 'librarian', 'text': 'not a public contact'}, self.actor_headers('planner'), status=400)

    async def test_agent_tool_publish_existing_stream_and_authenticated_sender(self):
        await self.post('/subscriptions', {'id': 'watch', 'stream': 'files', 'target': 'librarian', 'type': 'file.created'})
        args = {'stream': 'files', 'type': 'file.created', 'payload': {'path': 'fixture.txt'}, 'id': 'publish-once', 'publisher': 'forged'}
        event = await self.post('/tools/emit_event', args, self.actor_headers('planner'))
        again = await self.post('/tools/emit_event', args, self.actor_headers('planner'))
        self.assertEqual(event['id'], again['id'])
        self.assertEqual(event['publisher'], 'planner')
        for _ in range(2):
            conflict=await self.post('/tools/emit_event', {**args, 'payload': {'path': 'other'}}, self.actor_headers('planner'), status=400)
            self.assertEqual(conflict,{'error':'publication ID reused with different content',
                                       'code':'publication_id_conflict','retryable':False})
        health=await self.get('/publication_conflicts')
        self.assertEqual(len(health),1)
        self.assertEqual(health[0]['conflicts_since_acceptance'],2)
        self.assertEqual(set(health[0]),{'publisher','stream','conflicts_since_acceptance','last_conflict_at'})
        self.assertEqual((await self.post('/tools/emit_event',args,self.actor_headers('planner')))['id'],event['id'])
        self.assertEqual(await self.get('/publication_conflicts'),[])
        await self.post('/tools/emit_event', {**args, 'stream': 'missing'}, self.actor_headers('planner'), status=400)
        await self.post('/tick', {})
        instance = service.execution(self.app['service'], 'identity:librarian')
        self.assertEqual(len(self.requests[instance]), 1)
        self.assertIn('librarian identity', next(iter(self.requests[instance].values()))['context']['instructions'])
        # Same payload can deliberately occur again under a different publication identity.
        second = await self.post('/tools/emit_event', {**args, 'id': 'publish-again'}, self.actor_headers('planner'))
        self.assertNotEqual(second['id'], event['id'])

    async def test_outbox_retries_a_lost_runtime_ack_without_another_job(self):
        await self.post('/subscriptions', {'id': 'watch', 'stream': 'files', 'target': 'librarian'})
        await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {}, 'id': 'once'})
        self.fail_after_accept = True
        await self.post('/tick', {})
        pending = await self.get('/deliveries')
        self.assertEqual(pending[0]['status'], 'pending')
        await self.post('/tick', {})
        self.assertEqual((await self.get('/deliveries'))[0]['status'], 'accepted')
        instance = service.execution(self.app['service'], 'identity:librarian')
        self.assertEqual(len(self.requests[instance]), 1)

    async def test_addressed_messages_and_own_inbox_are_events(self):
        event = await self.post('/tools/send_message', {'to': 'librarian', 'text': 'Check this', 'id': 'message1'}, self.actor_headers('planner'))
        self.assertEqual(event['stream'], 'agent.messages')
        self.assertEqual(event['publisher'], 'planner')
        self.assertEqual(await self.post('/tools/inbox', {}, self.actor_headers('planner')), [])
        self.assertEqual((await self.post('/tools/inbox', {}, self.actor_headers('librarian')))[0]['id'], event['id'])
        await self.post('/tick', {})
        target = service.execution(self.app['service'], 'identity:librarian')
        self.assertIn('Check this', next(iter(self.requests[target].values()))['text'])

    async def test_semantic_evaluator_does_not_wake_target_until_confirmed(self):
        await self.post('/tools/subscribe_events', {'streams':['files'],
            'condition': 'Does this report contain a concrete action?', 'result_stream': 'findings'},self.actor_headers('librarian'))
        await self.post('/subscriptions', {'id': 'confirmed', 'stream': 'findings', 'target': 'librarian'})
        event = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'path': 'report.txt'}})
        await self.post('/tick', {})
        evaluations = await self.get('/evaluations')
        self.assertEqual(len(evaluations), 1)
        target = service.execution(self.app['service'], 'identity:librarian')
        self.assertNotIn(target, self.requests)
        evaluator = evaluations[0]['id']
        headers = {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], evaluator)}
        await self.post('/tools/report_evaluation', {'outcome': 'confirmed', 'evidence': []}, headers, status=400)
        body = {'outcome': 'confirmed', 'evidence': [{'path': 'report.txt', 'quote': 'Please review'}], 'finding': 'Action present'}
        report = await self.post('/tools/report_evaluation', body, headers)
        await self.post('/tools/report_evaluation', body, headers,status=400)
        self.assertEqual(self.instances[evaluator]['state'],'complete')
        await self.post('/tick', {})
        self.assertEqual(len(self.requests[target]), 1)
        finding = (await self.get('/events?stream=findings'))[0]
        self.assertEqual(finding['causation'], event['id'])
        self.assertEqual(finding['payload']['evaluator'], evaluator)
        await self.post('/tools/spawn_ephemeral', {'text': 'nested'}, headers, status=400)

    async def test_negative_and_indeterminate_findings_do_not_publish_target_event(self):
        for index, outcome in enumerate(('not_met', 'indeterminate')):
            await self.post('/subscriptions', {'id': 'semantic' + str(index), 'stream': 'files', 'type': outcome,
                'target': 'librarian', 'condition': 'Check condition', 'result_stream': 'findings'})
            await self.post('/events', {'stream': 'files', 'type': outcome, 'payload': {}})
            await self.post('/tick', {})
            pending = [item for item in await self.get('/evaluations') if item.get('outcome') == 'pending']
            self.assertEqual(len(pending), 1)
            evaluation = pending[0]
            headers = {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], evaluation['id'])}
            await self.post('/tools/report_evaluation', {'outcome': outcome, 'evidence': []}, headers)
        self.assertEqual(await self.get('/events?stream=findings'), [])

    async def test_filesystem_cursor_and_publication_commit_together(self):
        await self.post('/sources', {'id': 'folder', 'kind': 'filesystem', 'path': str(self.work), 'stream': 'files'})
        await self.post('/tick', {})
        (self.work / 'new.txt').write_text('fixture')
        await self.post('/tick', {})
        await self.post('/tick', {})
        events = await self.get('/events?stream=files')
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['type'], 'file.created')
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            self.assertIn(str(self.work / 'new.txt'), dbs.require(db, 'cursors', 'folder')['files'])

    async def test_station_private_tree_and_ephemeral_scope(self):
        parent = service.execution(self.app['service'], 'identity:librarian')
        self.assertIn('knowledgetrees', self.instances[parent]['station']['mcp'])
        ephemeral = await self.post('/tools/spawn_ephemeral', {'text': 'one job', 'id': 'job1'}, self.actor_headers('librarian'))
        await self.post('/tools/spawn_ephemeral', {'text': 'different job', 'id': 'job1'}, self.actor_headers('librarian'), status=400)
        peer = await self.post('/tools/spawn_ephemeral', {'text': 'one job', 'id': 'job1'}, self.actor_headers('planner'))
        self.assertNotEqual(peer['id'], ephemeral['id'])
        self.assertNotEqual(peer['request'], ephemeral['request'])
        child = self.instances[ephemeral['id']]['station']
        self.assertEqual(child['directory'], self.instances[parent]['station']['directory'])
        self.assertIn('knowledgetrees', child['mcp'])
        self.requests[ephemeral['id']][ephemeral['request']]['state'] = 'complete'
        await self.post('/tools/complete_job',{'result':'Generated completed result'},
            {'Authorization':'Bearer '+service.tool_token(self.app['service'],ephemeral['id'])})
        await self.post('/tick', {})
        result = next(item for item in await self.get('/ephemera') if item['id'] == ephemeral['id'])
        self.assertEqual(result['state'], 'complete')
        await self.post('/tools/emit_event', {'stream': 'files', 'type': 'after-life', 'payload': {}},
            {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], ephemeral['id'])}, status=400)

    async def test_ephemeral_inbox_and_external_mailbox_attribution(self):
        await self.post('/tools/send_message', {'to': 'librarian', 'text': 'private parent input'}, self.actor_headers('planner'))
        job = await self.post('/tools/spawn_ephemeral', {'text': 'one job', 'id': 'inbox-job'}, self.actor_headers('librarian'))
        headers = {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], job['id'])}
        self.assertEqual(await self.post('/tools/inbox', {}, headers), [])
        child_message = await self.post('/tools/send_message', {'to': job['id'], 'text': 'child input'}, self.actor_headers('planner'))
        self.assertEqual([event['id'] for event in await self.post('/tools/inbox', {}, headers)], [child_message['id']])
        await self.post('/mailboxes', {'id': 'bridge'})
        outgoing = await self.post('/tools/send_message', {'to': 'mailbox:bridge', 'text': 'external output'}, self.actor_headers('planner'))
        self.assertEqual((await self.get('/mailboxes/bridge/messages'))[0]['id'], outgoing['id'])
        incoming = await self.post('/mailboxes/bridge/messages', {'to': 'librarian', 'text': 'external input'})
        self.assertEqual(incoming['publisher'], 'mailbox:bridge')
        user = await self.post('/tools/send_message', {'to': 'user', 'text': 'user output'}, self.actor_headers('planner'))
        self.assertEqual(user['stream'], 'user.messages')

    async def test_execution_receipts_cannot_be_forged_by_admin_object_api(self):
        for kind in ('ephemera', 'evaluations', 'source_status'):
            await self.post('/' + kind, {'id': 'forged'}, status=400)

    async def test_restart_preserves_pending_delivery_and_excludes_second_controller(self):
        await self.post('/subscriptions', {'id': 'restart-watch', 'stream': 'files', 'target': 'librarian'})
        event = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {}, 'id': 'restart-event'})
        duplicate = web.AppRunner(service.application(self.app['service']['root'], self.app['service']['config'], self.url))
        with self.assertRaisesRegex(RuntimeError, 'another controller'):
            await duplicate.setup()
        await self.runner.cleanup()
        replacement = service.application(self.app['service']['root'], self.app['service']['config'], self.url)
        self.runner, self.url = await start(replacement)
        self.addAsyncCleanup(self.runner.cleanup)
        self.app = replacement
        self.app['service']['url'] = self.url
        await self.post('/tick', {})
        await self.post('/tick', {})
        target = service.execution(self.app['service'], 'identity:librarian')
        self.assertEqual(len(self.requests[target]), 1)
        self.assertEqual((await self.get('/events?stream=files'))[0]['id'], event['id'])
        self.assertEqual((await self.get('/deliveries'))[0]['status'], 'accepted')

    async def test_historical_import_never_wakes_or_replays_effects(self):
        await self.post('/subscriptions', {'id': 'history-watch', 'stream': 'files', 'target': 'librarian'})
        body={'events':[{'id':'archive-entry-1','stream':'files','type':'historical.message',
            'publisher':'user','payload':{'text':'historical instruction'},'at':1}]}
        first=await self.post('/events/import',body)
        second=await self.post('/events/import',body)
        self.assertEqual(first,second)
        self.assertEqual(first['woken'],0)
        self.assertEqual(await self.get('/deliveries'),[])
        self.assertEqual(self.requests,{})

    async def test_sink_receipts_skip_accepted_and_retry_uncertain_operations(self):
        from tests.cointos import effect_fixture
        effect_fixture.calls.clear();effect_fixture.results.clear()
        await self.post('/streams',{'id':'receipts'})
        await self.post('/sinks',{'id':'out','module':'tests.cointos.effect_fixture','receipt_stream':'receipts'})
        await self.post('/subscriptions',{'id':'out','stream':'user.messages','sink':'out'})
        await self.post('/tools/send_message',{'to':'user','text':'one'},self.actor_headers('planner'))
        await self.post('/tick',{});await self.post('/tick',{})
        self.assertEqual(len(effect_fixture.calls),1)
        receipts=await self.get('/events?stream=receipts')
        self.assertEqual(len(receipts),1)
        self.assertEqual(receipts[0]['type'],'delivery.accepted')
        effect_fixture.results.append({'ok':False,'error':'connection lost; unknown acceptance'})
        await self.post('/tools/send_message',{'to':'user','text':'two'},self.actor_headers('planner'))
        await self.post('/tick',{});await self.post('/tick',{})
        self.assertEqual(len(effect_fixture.calls),3)
        self.assertEqual((await self.get('/deliveries'))[-1]['status'],'accepted')

    async def test_ephemeral_history_delegates_only_selected_events_without_persona(self):
        parent=self.app['service']['root']/'identities/librarian/agent.json'
        value=json.loads(parent.read_text());value['event_history']={'max_events':5,'trim_events':2,'include':[{'stream':'files'}]}
        parent.write_text(json.dumps(value))
        await self.post('/events',{'stream':'files','type':'changed','payload':{'text':'delegated evidence'}})
        child=await self.post('/tools/spawn_ephemeral',{'id':'delegated','text':'one job','include_event_history':True},self.actor_headers('librarian'))
        request=self.requests[child['id']][child['request']]
        self.assertIn('delegated evidence',str(request['context']['history']))
        self.assertNotIn('librarian identity',request['context']['instructions'])
        self.assertIn('knowledgetrees',self.instances[child['id']]['station']['mcp'])

    async def test_portable_bundle_stages_history_and_cursor_without_waking(self):
        definition={'id':'ported','station':'desk','backend':'fixture','context':'portable identity',
            'event_history':{'max_events':5,'trim_events':2,'include':[{'stream':'imported'}]}}
        bundle={'format':'cointos.bundle.v1','station':{'id':'desk','directory':str(self.work),'tools':['read']},
            'identity':definition,'streams':[{'id':'imported'}],
            'sources':[{'id':'disabled-clock','kind':'timer','stream':'imported','every_seconds':10,'enabled':False}],
            'subscriptions':[{'id':'ported-events','stream':'imported','target':'ported'}],
            'history_events':[{'id':'historical','stream':'imported','type':'message.received','publisher':'user',
                'at':1,'payload':{'text':'retain this history'}}], 'cursor_seeds':{'disabled-clock':{'next':100}}}
        checked=await self.post('/imports/check',bundle)
        self.assertTrue(checked['ready'])
        self.assertFalse(any(item['id']=='ported' for item in await self.get('/identities')))
        imported=await self.post('/imports',bundle)
        self.assertEqual(imported['state'],'staged')
        self.assertEqual(self.requests,{})
        self.assertEqual(await self.get('/deliveries'),[])
        self.assertFalse((await self.get('/sources'))[-1]['enabled'])
        folder=self.app['service']['root']/'identities/ported'
        self.assertTrue((folder/'agent.json').exists())
        await self.post('/imports/ported/activate',{})
        self.assertTrue((await self.get('/sources'))[-1]['enabled'])

    async def test_event_files_keep_full_text_and_read_tool_is_caller_scoped(self):
        await self.post('/subscriptions',{'id':'full-event','stream':'files','target':'librarian'})
        text='full original instruction '*80
        event=await self.post('/events',{'stream':'files','type':'changed','payload':{'text':text}})
        await self.post('/tick',{})
        read=await self.post('/tools/read_event',{'id':event['id']},self.actor_headers('librarian'))
        self.assertEqual(read['payload']['text'],text)
        self.assertEqual(await self.post('/tools/read_event',{'id':read['seq']},self.actor_headers('librarian')),read)
        await self.post('/tools/read_event',{'id':read['seq']},self.actor_headers('planner'),status=400)
        await self.post('/tools/read_event',{'id':event['id']},self.actor_headers('planner'),status=400)

    async def test_addressed_message_waits_behind_recipient_hold_without_resuming(self):
        for hold in ('paused','stopped'):
            with dbs.transaction(self.app['service']['root']) as db:
                target=dbs.require(db,'identities','librarian');target['state']=hold
                dbs.put(db,'identities','librarian',target)
            event=await self.post('/tools/send_message',{'to':'librarian','text':'retained '+hold,'id':'held-'+hold},self.actor_headers('planner'))
            self.assertEqual(event['stream'],'agent.messages')
            await self.post('/tick',{})
            with dbs.transaction(self.app['service']['root']) as db:
                target=dbs.require(db,'identities','librarian')
                self.assertEqual(target['state'],hold)
                target['state']='active';dbs.put(db,'identities','librarian',target)
            await self.post('/tick',{})
        deliveries=await self.get('/deliveries')
        self.assertEqual(len(deliveries),2)
        self.assertTrue(all(row['status']=='accepted' for row in deliveries))

    async def test_cron_schedule_is_exposed_and_accepted_through_agent_tool(self):
        catalog=await self.post('/tools/catalog',{},self.actor_headers('librarian'))
        schedule=next(tool for tool in catalog if tool['name']=='schedule_event')
        self.assertEqual(schedule['inputSchema']['properties']['cron']['type'],'string')
        source=await self.post('/tools/schedule_event',{'id':'cron-reminder','message':'requested cron reminder',
            'cron':'0 9 * * 1-5','timezone':'Australia/Sydney'},self.actor_headers('librarian'))
        self.assertEqual(source['cron'],'0 9 * * 1-5')
        self.assertEqual(source['timezone'],'Australia/Sydney')

    @pytest.mark.usefixtures('persona_only')
    async def test_ephemeral_conversation_wait_any_stream_parent_wake_and_explicit_completion(self):
        parent_headers=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'conversation','text':'Discuss two generated events, then finish.'},parent_headers)
        child=job['id'];headers={'Authorization':'Bearer '+service.tool_token(self.app['service'],child)}
        self.assertEqual(self.instances[child]['completion'],'explicit')
        subscribed=await self.post('/tools/subscribe_events',{'streams':['agent.messages']},headers)
        self.assertEqual(subscribed['subscriptions'][0]['id'],'messages.'+child)
        startup=self.requests[child][job['request']]['context']['instructions']
        self.assertIn('Your parent is librarian',startup)
        self.assertIn('wait_for_events',startup)
        self.assertIn('If exposed directly',startup)
        self.assertIn('return await tools.cointos.complete_job({result:"your verified summary"})',startup)
        self.assertIn('parent-tree and job-private information must not be sent to unrelated identities',startup)
        self.assertIn('Local-only inference does not grant permission',startup)
        await self.post('/tools/send_message',{'to':'librarian','text':'Question from child','id':'question'},headers)
        await self.post('/tick',{})
        parent=service.execution(self.app['service'],'identity:librarian')
        self.assertTrue(any('Question from child' in request['text'] for request in self.requests[parent].values()))
        for request in self.requests[child].values():request['state']='complete'
        # An ordinary assistant turn ended: the job remains idle and can wait.
        self.assertEqual((await self.get('/ephemera'))[0]['state'],'idle')
        waiting=await self.start_wait({'streams':['files','findings'],'type':'ready','id':'wait-first'},headers,child)
        self.assertEqual((await self.get('/ephemera'))[0]['state'],'waiting')
        await self.post('/events',{'stream':'findings','type':'wrong-kind','payload':{'text':'not a match'}})
        await self.post('/tick',{})
        self.assertTrue(self.instances[child]['awaiting_event'])
        self.assertEqual(len(self.requests[child]),1)
        await self.post('/events',{'stream':'findings','type':'ready','payload':{'text':'first matching event'}})
        await self.post('/tick',{})
        self.assertFalse(self.instances[child]['awaiting_event'])
        self.assertEqual(len(self.requests[child]),2)
        await self.admit_wait(waiting,child)
        for request in self.requests[child].values():request['state']='complete'
        await self.post('/tools/unsubscribe_events',{'streams':['files','findings','agent.messages']},headers)
        waiting=await self.start_wait({'id':'wait-parent'},headers,child)
        await self.post('/tools/send_message',{'to':child,'text':'Parent can always wake you','id':'wake-child'},parent_headers)
        await self.post('/tick',{})
        self.assertFalse(self.instances[child]['awaiting_event'])
        self.assertEqual(len(self.requests[child]),3)
        await self.admit_wait(waiting,child)
        result=await self.post('/tools/complete_job',{'id':'finished','result':'Verified generated result'},headers)
        self.assertEqual(result['state'],'complete')
        await self.post('/tick',{})
        lifecycle=await self.get('/events?stream=agent.lifecycle.'+child)
        self.assertEqual(sum(event['type']=='ephemeral.complete' for event in lifecycle),1)
        retained=(await self.get('/ephemera'))[0]
        self.assertEqual(retained['result']['output'],{'type':'job.result','text':'Verified generated result'})
        self.assertGreaterEqual(len(self.requests[parent]),2)
        await self.post('/tools/send_message',{'to':'librarian','text':'too late'},headers,status=400)

    async def test_child_subscriptions_preserve_addressing_and_hosted_locality(self):
        job=await self.post('/tools/spawn_ephemeral',{'id':'private-wait','text':'Generated subscription check'},self.actor_headers('librarian'))
        headers={'Authorization':'Bearer '+service.tool_token(self.app['service'],job['id'])}
        await self.post('/tools/subscribe_events',{'streams':['agent.messages'],'equals':{'payload.to':'planner'}},headers,status=400)
        await self.post('/streams',{'id':'local-only','local_only':True})
        with dbs.transaction(self.app['service']['root']) as db:
            record=dbs.require(db,'ephemera',job['id']);record['backend_location']='hosted'
            dbs.put(db,'ephemera',record['id'],record)
        await self.post('/tools/subscribe_events',{'streams':['local-only']},headers,status=400)
        await self.post('/tools/subscribe_events',{'streams':['missing-stream']},headers,status=400)

    @pytest.mark.usefixtures('persona_only')
    async def test_revive_completed_job_keeps_context_old_result_and_logical_address(self):
        parent_headers=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'revivable','text':'Original generated task'},parent_headers)
        old=job['id'];child_headers={'Authorization':'Bearer '+service.tool_token(self.app['service'],old)}
        await self.post('/tools/complete_job',{'result':'First immutable result'},child_headers)
        await self.post('/tick',{})
        transcript={'format':'opencode.projected.v1','data':{'info':{'id':'ses_generated_old'},'messages':[
            {'id':'msg_original','type':'user','text':'Original generated conversation'},
            {'id':'msg_answer','type':'assistant','content':[{'type':'text','text':'First immutable result'}],'finish':'stop'}]}}
        self.transcripts[old]=transcript
        revived=await self.post('/tools/revive_ephemeral',{'id':old,'operation':'again'},parent_headers)
        new=revived['id'];self.assertNotEqual(new,old)
        self.assertEqual(revived['origin'],old)
        self.assertEqual(revived['state'],'waiting')
        self.assertEqual(self.instances[new]['history'],transcript)
        self.assertNotIn(new,self.requests)  # no invented model request before the parent speaks
        with dbs.transaction(self.app['service']['root']) as db:
            retired=dbs.require(db,'ephemera',old)
            self.assertEqual(retired['successor'],new)
            self.assertEqual(retired['result']['output']['text'],'First immutable result')
        again=await self.post('/tools/revive_ephemeral',{'id':old,'operation':'again'},parent_headers)
        self.assertEqual(again['id'],new)
        await self.post('/tools/revive_ephemeral',{'id':old,'operation':'again','text':'different'},parent_headers,status=400)
        await self.post('/tools/send_message',{'to':old,'text':'Continue this same conversation','id':'old-handle-wake'},parent_headers)
        await self.post('/tick',{})
        self.assertFalse(self.instances[new]['awaiting_event'])
        self.assertEqual(len(self.requests[new]),1)
        revived_headers={'Authorization':'Bearer '+service.tool_token(self.app['service'],new)}
        message=await self.post('/tools/send_message',{'to':'librarian','text':'Revived child conversation','id':'revived-message'},revived_headers)
        self.assertEqual(message['publisher'],new)
        await self.post('/tools/unsubscribe_events',{'streams':['agent.messages']},revived_headers)
        for request in self.requests[new].values():request['state']='complete'
        waiting=await self.start_wait({'id':'wait-new-address'},revived_headers,new)
        await self.post('/tools/send_message',{'to':new,'text':'Reply to current publisher','id':'new-handle-wake'},parent_headers)
        await self.post('/tick',{})
        await self.admit_wait(waiting,new)
        self.assertEqual(len(self.requests[new]),2)  # exactly one delivery for each address
        previous=await self.post('/tools/read_previous_transcript',{'execution':old,'format':'raw','index':0},revived_headers)
        self.assertEqual(previous['transcript'],transcript['data']['messages'][:1])
        await self.post('/tools/complete_job',{'result':'Second incarnation result'},revived_headers)
        await self.post('/tick',{})
        events=await self.get('/events?stream=agent.lifecycle.'+old)
        completions=[event for event in events if event['type']=='ephemeral.complete']
        self.assertEqual({event['payload']['execution'] for event in completions},{old,new})
        self.assertEqual(self.instances[old]['result'],'First immutable result')

    async def test_revive_refuses_missing_artifacts_and_deleted_tombstones(self):
        parent=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'not-blank','text':'Original retained task'},parent)
        child={'Authorization':'Bearer '+service.tool_token(self.app['service'],job['id'])}
        await self.post('/tools/complete_job',{'result':'Done'},child)
        # The generated runtime's default empty export is not sufficient retained conversation.
        await self.post('/tools/revive_ephemeral',{'id':job['id'],'operation':'missing'},parent,status=400)
        self.instances[job['id']]['state']='deleted'
        await self.post('/tools/revive_ephemeral',{'id':job['id'],'operation':'deleted'},parent,status=400)
        with dbs.transaction(self.app['service']['root']) as db:
            self.assertNotIn('successor',dbs.require(db,'ephemera',job['id']))

    @pytest.mark.usefixtures('persona_only')
    async def test_message_to_completed_job_revives_once_and_retries_one_original_input(self):
        parent=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'auto-revivable','text':'Retained original task'},parent)
        old=job['id'];child={'Authorization':'Bearer '+service.tool_token(self.app['service'],old)}
        await self.post('/tools/complete_job',{'result':'Old immutable completion'},child)
        self.transcripts[old]={'format':'opencode.projected.v1','data':{'info':{'id':'ses_auto_old'},'messages':[
            {'type':'user','text':'Retained private generated conversation'},
            {'type':'assistant','finish':'stop','content':[{'type':'text','text':'Old immutable completion'}]}]}}
        original_runtime=service.runtime
        async def unavailable_recipient(controller,path,body=None):
            if path=='instances/'+old+'/status':raise ValueError('HTTP 503: recipient unavailable')
            return await original_runtime(controller,path,body)
        body={'to':old,'text':'New message should revive the same logical job','id':'auto-wake-once'}
        with patch.object(service,'runtime',side_effect=unavailable_recipient):
            published=await self.post('/tools/send_message',body,parent)
            await self.post('/tick',{})
        with dbs.transaction(self.app['service']['root']) as db:
            self.assertNotIn('successor',dbs.require(db,'ephemera',old))
        self.fail_after_accept=True
        await self.post('/tick',{})
        with dbs.transaction(self.app['service']['root']) as db:
            new=dbs.require(db,'ephemera',old)['successor']
        self.assertEqual(len(self.requests[new]),1)
        replay=await self.post('/tools/send_message',body,parent)
        self.assertEqual(replay['id'],published['id'])
        await self.post('/tick',{})
        self.assertEqual(len(self.requests[new]),1)
        self.assertEqual(len(await self.get('/ephemera')),2)
        self.assertEqual(self.instances[old]['result'],'Old immutable completion')
        with dbs.transaction(self.app['service']['root']) as db:
            rows=list(db.execute('SELECT status FROM deliveries WHERE event=?',(published['id'],)))
            self.assertEqual([row['status'] for row in rows],['accepted'])

    async def test_message_to_pruned_job_is_accepted_but_truthfully_undeliverable(self):
        parent=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'pruned-auto','text':'Old task'},parent)
        child={'Authorization':'Bearer '+service.tool_token(self.app['service'],job['id'])}
        await self.post('/tools/complete_job',{'result':'Done'},child)
        message=await self.post('/tools/send_message',{'to':job['id'],'text':'Cannot restore absent transcript','id':'pruned-wake'},parent)
        await self.post('/tick',{})
        with dbs.transaction(self.app['service']['root']) as db:
            row=db.execute('SELECT status,error FROM deliveries WHERE event=?',(message['id'],)).fetchone()
            self.assertEqual(row['status'],'undeliverable')
            self.assertIn('transcript unavailable',row['error'])
            self.assertNotIn('successor',dbs.require(db,'ephemera',job['id']))

    async def test_message_does_not_revive_or_discard_explicitly_stopped_child(self):
        parent=self.actor_headers('librarian')
        job=await self.post('/tools/spawn_ephemeral',{'id':'held-child','text':'Retained task'},parent)
        await self.post('/tools/control_ephemeral',{'id':job['id'],'action':'stop','operation':'parent-stops-child'},parent)
        event=await self.post('/tools/send_message',{'to':job['id'],'text':'Retain behind explicit hold','id':'held-child-message'},parent)
        await self.post('/tick',{})
        with dbs.transaction(self.app['service']['root']) as db:
            row=db.execute('SELECT status FROM deliveries WHERE event=?',(event['id'],)).fetchone()
            self.assertEqual(row['status'],'pending')
            self.assertNotIn('successor',dbs.require(db,'ephemera',job['id']))
        await self.post('/tools/control_ephemeral',{'id':job['id'],'action':'resume','operation':'parent-resumes-child'},parent)
        await self.post('/tick',{})
        with dbs.transaction(self.app['service']['root']) as db:
            row=db.execute('SELECT status FROM deliveries WHERE event=?',(event['id'],)).fetchone()
            self.assertEqual(row['status'],'accepted')
            self.assertNotIn('successor',dbs.require(db,'ephemera',job['id']))

    async def test_schedule_namespace_and_cancel_returned_identifier(self):
        source=await self.post('/tools/schedule_event',{'id':'reminder','message':'retain exact instruction',
            'every_seconds':100},self.actor_headers('librarian'))
        self.assertEqual(source['id'],'schedule.librarian.reminder')
        result=await self.post('/tools/cancel_schedule',{'id':source['id']},self.actor_headers('librarian'))
        self.assertFalse(result['enabled'])
        await self.post('/tools/cancel_schedule',{'id':source['id']},self.actor_headers('planner'),status=400)
