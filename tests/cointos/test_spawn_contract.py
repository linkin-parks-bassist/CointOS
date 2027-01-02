import asyncio
import contextlib
import json
import unittest
from unittest.mock import patch

import pytest
from cointos import mcp, service, storage
from tests.cointos import test_events as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


class SpawnContract(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.Events.asyncSetUp
    post=fixtures.Events.post
    get=fixtures.Events.get
    actor_headers=fixtures.Events.actor_headers

    async def spawn(self,**options):
        return await self.post('/tools/spawn_ephemeral',{'id':'generated','text':'Generated delegated task',**options},self.actor_headers('librarian'))
    def child_headers(self,job):
        return {'Authorization':'Bearer '+service.tool_token(self.app['service'],job['id'])}
    async def test_job_pressure_and_handoff_replay_with_recipient_history(self):
        svc = self.app['service']
        job = await self.spawn()
        old = job['id']
        headers = self.child_headers(job)
        definition = json.loads((svc['root'] / 'ephemera' / old / 'agent.json').read_text())
        self.assertEqual(definition['event_history'], {'max_events': 50, 'trim_events': 20})
        self.assertEqual(definition['context_reset_threshold'], .80)
        self.assertFalse(self.requests[old][job['request']]['context']['preserve_native_history'])
        for target, text in [('librarian', 'parent only'), (old, 'corrected assignment')]:
            await self.post('/tools/send_message', {'to': target, 'text': text}, self.actor_headers('planner'))
        await self.post('/tick', {})
        used = 110000

        async def api(state, path, body=None):
            if path == 'telemetry':
                return {'instances': {old: {'prompt_tokens': used}}}
            return await service.runtime(state, path, body)

        async def advance(owner, state=svc):
            return await service.context_control.advance(state, owner, 'fixture', api,
                                                          service.station_binding, service.execution)

        result = await advance(old)
        self.assertEqual(result['action'], 'yield_requested')
        notice = self.requests[old][result['flush_request']]
        self.assertIn('refresh_context', notice['text'])
        used = 100
        self.assertIsNone(await advance(old))
        self.assertEqual(sum(k.startswith('ctxrefresh_') for k in self.requests[old]), 1)
        handoff = {'handoff': 'Resume from [[what/is/the/plan.md]] at step two'}
        await self.post('/tools/refresh_context', handoff, headers)
        await self.post('/tools/refresh_context', handoff, headers)
        self.assertIsNone(await advance(old))
        for item in self.requests[old].values():
            item['state'] = 'complete'
        self.instances[old]['state'] = 'paused'
        self.assertIsNone(await advance(old))
        self.instances[old]['state'] = 'idle'
        self.fail_after_accept = True
        with self.assertRaisesRegex(ValueError, '503'):
            await advance(old)
        new = service.execution(svc, 'context-refresh:' + old)
        self.assertEqual((await advance(new, dict(svc)))['action'], 'rolled_over')
        self.assertIsNone(await advance(old))
        self.assertEqual(len(self.requests[new]), 1)
        continuation, = self.requests[new].values()
        self.assertIn('step two', continuation['text'])
        history = str(continuation['context']['history'])
        self.assertIn('Generated delegated task', history)
        self.assertIn('corrected assignment', history)
        self.assertNotIn('parent only', history)
        self.assertFalse(continuation['context']['preserve_native_history'])
        self.assertEqual(self.instances[new]['completion'], 'explicit')
        self.assertFalse(self.instances[new]['compaction'])
        self.assertEqual(self.instances[new]['station']['mcp']['knowledgetrees']['environment']['KT_MCP_PROJECT_DIR'],
                         str(svc['root'] / 'ephemera' / old))
        with storage.transaction(svc['root']) as db:
            self.assertEqual(storage.require(db, 'ephemera', old)['successor'], new)
            self.assertEqual(storage.require(db, 'subscriptions', 'messages.' + old)['execution'], new)
        await self.post('/tools/send_message', {'to': old, 'text': 'after refresh'}, self.actor_headers('librarian'))
        await self.post('/tick', {})
        followup, = [r for r in self.requests[new].values() if 'after refresh' in r['text']]
        self.assertIn('step two', str(followup['context']['history']))
        self.assertIn('corrected assignment', str(followup['context']['history']))

    async def test_job_context_refresh_emits_durable_context_refreshed_event(self):
        svc = self.app['service']
        job = await self.spawn()
        old = job['id']
        headers = self.child_headers(job)
        self.requests[old][job['request']]['state'] = 'complete'
        handoff = 'PRIVATE_JOB_HANDOFF verify counts at what/is/the/plan.md'
        await self.post('/tools/refresh_context', {'handoff': handoff}, headers)
        result = await service.context_control.advance(
            svc, old, 'fixture', service.runtime, service.station_binding, service.execution)
        new = result['execution']
        with storage.connect(svc['root']) as db:
            events = [event for event in storage.events(db, 'agent.lifecycle')
                      if event['type'] == 'context.refreshed']
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['publisher'], 'runtime')
        payload = event['payload']
        self.assertEqual(payload['kind'], 'ephemeral')
        self.assertEqual(payload['identity'], 'librarian')
        self.assertEqual(payload['job'], old)
        self.assertEqual(payload['origin'], old)
        self.assertEqual(payload['cause'], 'manual_refresh')
        self.assertEqual(payload['previous_execution'], old)
        self.assertEqual(payload['new_execution'], new)
        self.assertNotIn('PRIVATE_JOB_HANDOFF', json.dumps(payload))

    async def test_pressure_loop_notifies_busy_job_without_a_delivery(self):
        svc = self.app['service']
        svc['config']['context_guard_threshold'] = .61
        job = await self.spawn()
        owner = job['id']
        sent = asyncio.Event()
        original = service.runtime

        async def api(state, path, body=None):
            if path == 'telemetry':
                return {'instances': {owner: {'prompt_tokens': 85000, 'active': True}}}
            value = await original(state, path, body)
            if path == 'instances/' + owner + '/inputs' and body['id'].startswith('ctxrefresh_'):
                sent.set()
            return value

        with patch.object(service, 'runtime', side_effect=api):
            svc['context_pressure_wake'].set()
            await asyncio.wait_for(sent.wait(), 3)
        notices = [r for r in self.requests[owner].values() if r['id'].startswith('ctxrefresh_')]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]['mode'], 'inject')

    async def test_scheduled_job_refresh_keeps_completion_and_direct_inbox(self):
        from cointos import scheduled_ephemera
        svc = self.app['service']
        job = await scheduled_ephemera.spawn_standalone(
            svc, {'name': 'test', 'station_id': 'desk', 'brief': 'inspect generated inventory',
                  'popup': False, 'backend': 'fixture'}, 'op', service.runtime, service.execution,
            service.station_binding)
        old = job['id']
        headers = self.child_headers(job)
        catalog = await self.post('/tools/catalog', {}, headers)
        self.assertTrue({'refresh_context', 'complete_job'} <= {t['name'] for t in catalog})
        self.assertEqual(self.instances[old]['completion'], 'explicit')
        await self.post('/tools/refresh_context', {'handoff': 'verify counts'}, headers)
        self.requests[old][job['request']]['state'] = 'complete'
        result = await service.context_control.advance(
            svc, old, 'fixture', service.runtime, service.station_binding, service.execution)
        new = result['execution']
        packet, = self.requests[new].values()
        self.assertIn('inspect generated inventory', str(packet['context']['history']))
        self.assertIn('verify counts', packet['text'])
        with storage.transaction(svc['root']) as db:
            for key in (old, new):
                inbox = storage.require(db, 'subscriptions', 'messages.' + key)
                self.assertEqual((inbox['target'], inbox['execution']), ('__standalone__', new))
        await self.post('/tools/complete_job', {'result': 'counts verified'}, self.child_headers({'id': new}))
        self.assertEqual(self.instances[new]['state'], 'complete')

    async def test_one_native_knowledge_interface_and_parent_binding(self):
        from pathlib import Path
        job=await self.spawn()
        binding=self.instances[job['id']]['station']
        config=binding['mcp']['knowledgetrees']['environment']
        folder=self.app['service']['root']/'ephemera'/job['id']
        self.assertEqual(config['KT_MCP_PROJECT_DIR'],str(folder))
        registry=json.loads(Path(config['KT_CONFIG']).read_text())
        self.assertIn('parent',registry['roots'])
        self.assertIn('cointos',registry['roots'])
        catalog=await self.post('/tools/catalog',{},self.child_headers(job))
        self.assertFalse(any(t['name'].startswith('knowledge_') for t in catalog))
        await self.post('/tools/knowledge_lookup',{'question':'what is a station'},self.child_headers(job),status=400)

    async def test_missing_grant_omits_parent_and_lifecycle_opt_out(self):
        from pathlib import Path
        job=await self.spawn(configuration={'parent_knowledge':'none','notify_parent':False})
        config=self.instances[job['id']]['station']['mcp']['knowledgetrees']['environment']
        self.assertNotIn('parent',json.loads(Path(config['KT_CONFIG']).read_text())['roots'])
        subscriptions=await self.get('/subscriptions')
        self.assertFalse(any(s['id']=='job.lifecycle.'+job['id'] for s in subscriptions))
    async def test_runtime_completion_revokes_tools_before_upper_reconciliation(self):
        job = await self.spawn(configuration={'agent_tools': ['list_streams']})
        self.requests[job['id']][job['request']]['state'] = 'complete'
        persistent = await self.post('/tools/catalog', {}, self.actor_headers('librarian'))
        self.assertNotIn('complete_job', {tool['name'] for tool in persistent})
        env = {'AGENT_EVENTS_URL': self.url,
               'AGENT_EVENTS_TOKEN': service.tool_token(self.app['service'], job['id'])}
        with patch.dict('os.environ', env, clear=True):
            catalog = await asyncio.to_thread(mcp.respond, {'method': 'tools/list'})
            completion = await asyncio.to_thread(mcp.respond, {'method': 'tools/call', 'params': {
                'name': 'complete_job', 'arguments': {'result': 'Generated terminal result'}}})
        self.assertEqual({tool['name'] for tool in catalog['tools']}, {'complete_job', 'list_streams', 'refresh_context'})
        self.assertEqual(completion, {'content': []})
        self.assertEqual(self.instances[job['id']]['result'], 'Generated terminal result')
        # Deliberately retain a lying cached observation; runtime still wins immediately.
        with storage.transaction(self.app['service']['root']) as db:
            cached=storage.require(db,'ephemera',job['id']);cached['state']='running';storage.put(db,'ephemera',job['id'],cached)
        await self.post('/tools/list_streams',{},self.child_headers(job),status=400)
        observed=await self.post('/tools/ephemeral_status',{'id':job['id']},self.actor_headers('librarian'))
        self.assertEqual(observed['state'],'complete');self.assertEqual(observed['state_source'],'runtime')
        await self.post('/tick',{});await self.post('/tick',{})
        events=await self.get('/events?stream=agent.lifecycle.'+job['id'])
        self.assertEqual([e['type'] for e in events],['ephemeral.complete'])
        self.assertIn('runtime_revision',events[0]['payload']['details'])
        parent=service.execution(self.app['service'],'identity:librarian')
        self.assertEqual(len(self.requests[parent]),1)
    async def test_spawn_intent_retries_keep_resolved_options(self):
        job=await self.spawn();self.backends={'another':{'location':'local'}}
        again=await self.spawn();self.assertEqual(again['id'],job['id']);self.assertEqual(again['backend'],'fixture')

    async def test_identity_control_intent_and_desire_commit_together_and_replay_cannot_regress(self):
        original=service.runtime
        async def unavailable(controller,path,body=None):
            if path.endswith('/control'):raise ValueError('HTTP 503: generated acknowledgement lost')
            return await original(controller,path,body)
        with patch.object(service,'runtime',side_effect=unavailable):
            await self.post('/identities/librarian/pause',{'id':'hold'},status=503)
        controls=await self.get('/controls');self.assertEqual(controls[-1]['state'],'pending')
        identities=await self.get('/identities');self.assertEqual(identities[0]['desired_state'],'paused')
        await self.post('/tick',{})
        self.assertEqual((await self.get('/controls'))[-1]['state'],'applied')
        await self.post('/identities/librarian/resume',{'id':'unhold'})
        await self.post('/identities/librarian/pause',{'id':'hold'})
        identities=await self.get('/identities');self.assertEqual(identities[0]['desired_state'],'active')
        await self.post('/identities/librarian/delete',{'id':'delete'})
        await self.post('/identities/librarian/resume',{'id':'resurrect'},status=400)
        identities=await self.get('/identities');self.assertEqual(identities[0]['desired_state'],'deleted')

    async def test_partial_admission_reuses_existing_instance_despite_binding_drift(self):
        controller=self.app['service'];original_runtime=service.runtime;original_binding=service.station_binding
        child=service.execution(controller,'ephemeral:librarian:partial-binding')
        reject_input=True
        async def fail_first_input(state,path,body=None):
            nonlocal reject_input
            if path=='instances/'+child+'/inputs' and reject_input:
                reject_input=False
                raise ValueError('HTTP 503: generated input admission interruption')
            return await original_runtime(state,path,body)
        def changed_binding(*args,**kwargs):
            result=original_binding(*args,**kwargs)
            result['read_paths']=list(dict.fromkeys([*result.get('read_paths',[]),str(self.work)]))
            return result
        with patch.object(service,'runtime',side_effect=fail_first_input):
            with self.assertRaisesRegex(ValueError,'generated input admission interruption'):
                await service.spawn(controller,'librarian','Generated partial admission task','partial-binding')
            with contextlib.closing(storage.connect(controller['root'])) as db:
                staged=storage.require(db,'ephemera',child)
                retained_input=staged['input']
            self.assertTrue(staged['instance_created']);self.assertNotIn(child,self.requests)
            with patch.object(service,'station_binding',side_effect=changed_binding):
                recovered=await service.spawn(controller,'librarian','Generated partial admission task','partial-binding')
        self.assertEqual(recovered['id'],child)
        self.assertEqual(recovered['admission'],'accepted')
        self.assertEqual(self.requests[child][recovered['request']]['text'],retained_input['text'])
        creations=[body for method,path,body in self.runtime_calls if method=='POST' and path==['instances'] and body['id']==child]
        self.assertEqual(len(creations),1)
        with contextlib.closing(storage.connect(controller['root'])) as db:
            self.assertEqual(storage.require(db,'ephemera',child)['input'],retained_input)

    def copied_controller(self,name):
        original=self.app['service'];root=storage.initialize(self.root/name)
        with contextlib.closing(storage.connect(original['root'])) as source,contextlib.closing(storage.connect(root)) as target:
            source.backup(target)
        return {**original,'root':root,'spawn_locks':{}}

    def strict_global_runtime(self):
        original=service.runtime;accepted={}
        async def call(state,path,body=None):
            if body is not None and path.startswith('instances/') and path.endswith('/inputs'):
                owner=path.split('/')[1];prior=accepted.get(body['id'])
                if prior is not None and prior!=(owner,body):
                    raise ValueError('HTTP 400: request ID reused with different arguments')
                result=await original(state,path,body)
                accepted[body['id']]=(owner,body)
                return result
            return await original(state,path,body)
        return call,accepted

    @pytest.mark.usefixtures('persona_only')
    async def test_same_operation_across_roots_has_distinct_global_inputs_and_stable_retry(self):
        first_controller=self.app['service'];second_controller=self.copied_controller('new-profile')
        strict,accepted=self.strict_global_runtime()
        with patch.object(service,'runtime',side_effect=strict):
            first=await service.spawn(first_controller,'librarian','Generated first namespace task','same-operation')
            second=await service.spawn(second_controller,'librarian','Generated different namespace task','same-operation')
            again=await service.spawn(second_controller,'librarian','Generated different namespace task','same-operation')
        self.assertNotEqual(first['id'],second['id']);self.assertNotEqual(first['request'],second['request'])
        self.assertEqual(second['request'],again['request']);self.assertEqual(len(accepted),2)
        self.assertEqual(len(self.requests[second['id']]),1)

    @pytest.mark.usefixtures('persona_only')
    async def test_unaccepted_legacy_global_collision_rekeys_only_new_input_id(self):
        first_controller=self.app['service'];second_controller=self.copied_controller('legacy-new-profile')
        strict,accepted=self.strict_global_runtime();new_child=service.execution(second_controller,'ephemeral:librarian:legacy-operation')
        reject=True
        async def interrupted(state,path,body=None):
            nonlocal reject
            if path=='instances/'+new_child+'/inputs' and reject:
                reject=False;raise ValueError('HTTP 503: generated admission interruption')
            return await strict(state,path,body)
        with patch.object(service,'runtime',side_effect=interrupted):
            old=await service.spawn(first_controller,'librarian','Generated prior accepted task','legacy-operation')
            with self.assertRaisesRegex(ValueError,'generated admission interruption'):
                await service.spawn(second_controller,'librarian','Generated distinct new task','legacy-operation')
            old_payload=dict(self.requests[old['id']][old['request']])
            with storage.transaction(second_controller['root']) as db:
                pending=storage.require(db,'ephemera',new_child)
                pending['request']=old['request'];pending['input']['id']=old['request']
                payload_before=dict(pending['input'])
                storage.put(db,'ephemera',new_child,pending)
            repaired=await service._admit_ephemeral(second_controller,new_child)
            replay=await service._admit_ephemeral(second_controller,new_child)
        self.assertNotEqual(repaired['request'],old['request']);self.assertEqual(repaired['request'],replay['request'])
        self.assertEqual(repaired['admission'],'accepted')
        with contextlib.closing(storage.connect(second_controller['root'])) as db:
            after=storage.require(db,'ephemera',new_child)['input']
        self.assertEqual({k:v for k,v in after.items() if k!='id'},{k:v for k,v in payload_before.items() if k!='id'})
        self.assertEqual(self.requests[old['id']][old['request']],old_payload)
        self.assertEqual(len(accepted),2);self.assertEqual(len(self.requests[new_child]),1)
