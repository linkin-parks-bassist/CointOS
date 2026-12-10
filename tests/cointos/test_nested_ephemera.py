"""Nested delegation follows immediate parentage over the ordinary tool/event path."""
import contextlib
import json
import unittest
from cointos import service, storage, job_lifecycle
from tests.cointos import test_spawn_contract as fixtures


class NestedEphemera(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.SpawnContract.asyncSetUp
    post = fixtures.SpawnContract.post
    get = fixtures.SpawnContract.get
    actor_headers = fixtures.SpawnContract.actor_headers
    child_headers = fixtures.SpawnContract.child_headers

    async def spawn(self, parent=None, key='first', configuration=None):
        return await self.post('/tools/spawn_ephemeral', {'id':key,'text':'Generated nested job',
            **({'configuration':configuration} if configuration else {})},
            self.child_headers(parent) if parent else self.actor_headers('librarian'))

    async def test_chain_direct_lifecycle_and_messages_to_each_ancestor(self):
        first=await self.spawn()
        second=await self.spawn(first,'second')
        third=await self.spawn(second,'third')
        self.assertEqual(second['parent_job'],first['id'])
        self.assertNotIn('ancestors',third)
        self.assertEqual(third['parent'],second['id'])
        prompt=self.requests[third['id']][third['request']]['context']['instructions']
        self.assertIn('Your parent is '+second['id'],prompt)
        self.assertNotIn('Chain of command',prompt)
        self.assertNotIn('spawned by parent `librarian`',prompt)

        with storage.transaction(self.app['service']['root']) as db:
            record=storage.require(db,'ephemera',third['id'])
            subscription=storage.require(db,'subscriptions',job_lifecycle.subscription_name(record))
            self.assertEqual(subscription['target'],'librarian')
            self.assertEqual(subscription['execution'],second['id'])
            job_lifecycle.publish(db,record,'running',service.publish_tx,{'runtime_revision':300})
            deliveries=[dict(r) for r in db.execute('SELECT * FROM deliveries WHERE subscription=?',(subscription['id'],))]
        self.assertEqual(len(deliveries),1)
        await service.deliver(self.app['service'],deliveries[0])
        self.assertEqual(len(self.requests[second['id']]),2)
        self.assertEqual(len(self.requests[first['id']]),1)
        root=service.execution(self.app['service'],'identity:librarian')
        self.assertTrue(root not in self.requests)
        for ancestor in ('librarian',first['id'],second['id']):
            await self.post('/tools/send_message',{'to':ancestor,'text':'Generated direct ancestor message'},self.child_headers(third))
        await self.post('/tick',{})
        # All three ancestor addresses receive the actual message through normal events.
        for ancestor in (root,first['id'],second['id']):
            self.assertTrue(any('Generated direct ancestor message' in r['text'] for r in self.requests[ancestor].values()))

    async def test_standing_instructions_follow_owner_not_station_or_brief(self):
        root=self.app['service']['root']
        with storage.transaction(root) as db:
            owner=storage.require(db,'identities','librarian')
        path=service.event_context.identity_directory(root,owner)/'agent.json'
        config=json.loads(path.read_text())
        config['child_instructions']='Use the generated review policy.'
        config['release_orientation_to_children']=True
        path.write_text(json.dumps(config))
        first=await self.spawn(configuration={'instructions':'Custom persona', 'parent_knowledge':'none'})
        second=await self.spawn(first,'nested',configuration={'parent_knowledge':'none'})
        other=await self.post('/tools/spawn_ephemeral',{'text':'Unrelated fixture'},self.actor_headers('planner'))
        for job,expected in ((first,1),(second,1),(other,0)):
            req=self.requests[job['id']][job['request']]
            station=self.instances[job['id']]['station']
            self.assertEqual(station.get('released_owner_orientation'),str(path.parent) if expected else None)
            if expected:
                from pathlib import Path
                registry=Path(station['mcp']['knowledgetrees']['environment']['KT_CONFIG'])
                self.assertNotIn('parent',json.loads(registry.read_text())['roots'])
                self.assertNotIn(str(path.parent),station['knowledge_read'])
            self.assertEqual(req['context']['instructions'].count(config['child_instructions']),expected)
            self.assertNotIn(config['child_instructions'],req['text'])
        path.write_text(json.dumps({**config,'child_instructions':'Changed policy for future jobs.'}))
        await self.post('/tools/send_message',{'to':first['id'],'text':'Generated follow-up'},
                        self.actor_headers('librarian'))
        await self.post('/tick',{})
        followups=[r for key,r in self.requests[first['id']].items() if key!=first['request']]
        self.assertTrue(followups)
        for req in followups:
            self.assertEqual(req['context']['instructions'].count(config['child_instructions']),1)

    async def test_child_ceilings_and_immediate_parent_knowledge_and_controls(self):
        import json
        from pathlib import Path
        tools=['spawn_ephemeral','send_message','ephemeral_status','control_ephemeral']
        first=await self.spawn(configuration={'tools':['read'],'agent_tools':tools,'priority':7})
        second=await self.spawn(first,'second')
        self.assertEqual(self.instances[second['id']]['priority'],7)
        binding=self.instances[second['id']]['station']
        first_tree=(self.app['service']['root']/'ephemera'/first['id']/'.knowledge').resolve()
        registry=json.loads(Path(binding['mcp']['knowledgetrees']['environment']['KT_CONFIG']).read_text())
        self.assertEqual(registry['roots']['parent']['path'],str(first_tree))
        self.assertIn(str(first_tree),binding['knowledge_read'])
        await self.post('/tools/spawn_ephemeral',{'text':'Generated escalation','configuration':{'agent_tools':['*']}},self.child_headers(first),status=400)
        await self.post('/tools/spawn_ephemeral',{'text':'Generated native escalation','configuration':{'tools':['shell']}},self.child_headers(first),status=400)
        sibling=await self.spawn(key='sibling')
        await self.post('/tools/ephemeral_status',{'id':second['id']},self.child_headers(sibling),status=400)
        status=await self.post('/tools/ephemeral_status',{'id':second['id']},self.child_headers(first))
        self.assertEqual(status['id'],second['id'])
        await self.post('/tools/control_ephemeral',{'id':second['id'],'action':'pause'},self.child_headers(first))
        self.assertEqual(self.instances[second['id']]['state'],'paused')

    async def test_parent_scoped_retry_and_recovery(self):
        first=await self.spawn()
        sibling=await self.spawn(key='sibling')
        second=await self.spawn(first,'same')
        other=await self.spawn(sibling,'same')
        replay=await self.spawn(first,'same')
        self.assertNotEqual(second['id'],other['id'])
        self.assertEqual(second['id'],replay['id'])
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            stored=storage.require(db,'ephemera',second['id'])
        self.assertEqual(stored['parent_job'],first['id'])
        # Reconstruct the in-memory controller while reusing its durable database.
        controller={**self.app['service'],'spawn_locks':{}}
        recovered=await service._admit_ephemeral(controller,second['id'])
        self.assertEqual(recovered['admission'],'accepted')
        self.assertEqual(len(self.requests[second['id']]),1)

    async def test_nested_revival_preserves_context_lineage_and_parent_lifecycle_address(self):
        first=await self.spawn()
        second=await self.spawn(first,'second')
        self.transcripts[second['id']]={'format':'opencode.projected.v1','data':{'info':{'id':'generated'},'messages':[{'text':'Retained nested seed'}]}}
        await self.post('/tools/complete_job',{'result':'First nested result'},self.child_headers(second))
        revived=await self.post('/tools/revive_ephemeral',{'id':second['id'],'operation':'second-round','text':'Generated follow-up'},self.child_headers(first))
        self.assertNotEqual(revived['id'],second['id'])
        self.assertEqual(revived['parent_job'],first['id'])
        self.assertEqual(revived['parent'],first['id'])
        self.assertEqual(self.instances[revived['id']]['history'],self.transcripts[second['id']])
        # A revived parent keeps its children's lifecycle subscription and stable address.
        self.transcripts[first['id']]={'format':'opencode.projected.v1','data':{'info':{'id':'parent-generated'},'messages':[{'text':'Retained parent seed'}]}}
        await self.post('/tools/complete_job',{'result':'Parent first result'},self.child_headers(first))
        parent_again=await self.post('/tools/revive_ephemeral',{'id':first['id'],'operation':'parent-round','text':'Generated parent follow-up'},self.actor_headers('librarian'))
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            subscription=storage.require(db,'subscriptions','job.lifecycle.'+second['id'])
        self.assertEqual(subscription['execution'],parent_again['id'])
        third=await self.spawn(parent_again,'third')
        self.assertEqual(third['parent_job'],first['id'])
        self.assertEqual(third['parent'],first['id'])

    async def test_paused_parent_identity_allows_active_ephemeral_deliveries_and_tools_while_preserving_child_holds(self):
        child=await self.spawn(key='hosted-child')
        # Pause the persistent parent Coin itself.
        await service.control_identity(self.app['service'],'librarian','pause')
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            self.assertEqual(storage.require(db,'identities','librarian')['state'],'paused')
        # 1. Parent Coin itself stays paused: its tools are rejected and its deliveries stay held.
        await self.post('/tools/send_message',{'to':child['id'],'text':'blocked from paused parent'},self.actor_headers('librarian'),status=400)
        # 2. Active ephemeral child can still call tools (send_message + nested spawn_ephemeral) while parent is paused.
        sent=await self.post('/tools/send_message',{'to':'librarian','text':'progress update'},self.child_headers(child))
        self.assertTrue(sent['accepted'])
        nested=await self.spawn(child,'nested-helper')
        self.assertEqual(nested['parent_job'],child['id'])
        # 3. Delivery addressed to the active ephemeral child succeeds while parent is paused,
        #    whereas delivery addressed to the paused parent Coin itself stays held.
        ev=service.publish(self.app['service'],{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':child['id'],'text':'wake hosted child'}},'operator')
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            child_deliveries=[dict(r) for r in db.execute('SELECT * FROM deliveries WHERE event=?',(ev['id'],))]
            parent_deliveries=[dict(r) for r in db.execute('SELECT * FROM deliveries WHERE event=?',(sent['id'],))]
        self.assertEqual(len(child_deliveries),1)
        await service.deliver(self.app['service'],child_deliveries[0])
        self.assertEqual(len(self.requests[child['id']]),2)
        self.assertEqual(len(parent_deliveries),1)
        with self.assertRaises(service.DeliveryHeld):
            await service.deliver(self.app['service'],parent_deliveries[0])
        # 4. Real user hold on the child itself (pausing the child) still holds deliveries and blocks its tools.
        self.instances[child['id']]['state']='paused'
        ev2=service.publish(self.app['service'],{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':child['id'],'text':'held while child paused'}},'operator')
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            held_deliveries=[dict(r) for r in db.execute('SELECT * FROM deliveries WHERE event=?',(ev2['id'],))]
        self.assertEqual(len(held_deliveries),1)
        with self.assertRaises(service.DeliveryHeld) as ctx:
            await service.deliver(self.app['service'],held_deliveries[0])
        self.assertIn('explicitly paused',str(ctx.exception))
        await self.post('/tools/send_message',{'to':'librarian','text':'blocked while child paused'},self.child_headers(child),status=400)

    async def test_semantic_subscription_and_delivery_mode_updates_use_one_event_path(self):
        first=await self.spawn()
        headers=self.child_headers(first)
        simple=await self.post('/tools/subscribe_events',{'streams':['files']},headers)
        changed=await self.post('/tools/subscribe_events',{'streams':['files'],'delivery_mode':'queue'},headers)
        self.assertEqual(simple['subscriptions'][0]['id'],changed['subscriptions'][0]['id'])
        self.assertEqual(changed['subscriptions'][0]['delivery_mode'],'queue')
        await self.post('/tools/unsubscribe_events',{'streams':['files']},headers)
        semantic={'streams':['files'],'condition':'Does the generated report request action?','result_stream':'findings'}
        saved=await self.post('/tools/subscribe_events',semantic,headers)
        again=await self.post('/tools/subscribe_events',{**semantic,'delivery_mode':'inject'},headers)
        self.assertEqual(saved['subscriptions'][0]['id'],again['subscriptions'][0]['id'])
        await self.post('/tools/subscribe_events',{**semantic,'evaluator_backend':'absent'},headers,status=400)
        await self.post('/tools/subscribe_events',{'streams':['findings']},headers)
        await self.post('/events',{'stream':'files','type':'changed','payload':{'path':'generated.txt'}})
        await self.post('/tick',{})
        evaluations=await self.get('/evaluations')
        self.assertEqual(len(evaluations),1)
        evaluator={'id':evaluations[0]['id']}
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            record=storage.require(db,'ephemera',evaluator['id'])
        self.assertEqual(record['parent_job'],first['id'])
        self.assertFalse(record['notify_parent'])
        await self.post('/tools/report_evaluation',{'outcome':'confirmed','evidence':[{'path':'generated.txt'}]},self.child_headers(evaluator))
        await self.post('/tick',{})
        self.assertTrue(any('condition.confirmed' in r['text'] for r in self.requests[first['id']].values()))
        root=service.execution(self.app['service'],'identity:librarian')
        self.assertFalse(any('condition.confirmed' in r['text'] for r in self.requests.get(root,{}).values()))
