"""Nested delegation follows immediate parentage over the ordinary tool/event path."""
import contextlib
import json
import unittest

import pytest
from cointos import service, storage, job_lifecycle
from tests.cointos import test_spawn_contract as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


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

    @pytest.mark.usefixtures('persona_only')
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

    @pytest.mark.usefixtures('persona_only')
    async def test_hereditary_pause_and_matching_resume_preserve_independent_holds_and_lineage(self):
        # Lineage:
        #   librarian -> branch_a -> grand_a -> great_a
        #   librarian -> branch_b (independently paused before cascade)
        #   librarian -> branch_c (independently stopped before cascade)
        branch_a=await self.spawn(key='branch-a')
        grand_a=await self.spawn(branch_a,'grand-a')
        great_a=await self.spawn(grand_a,'great-a')
        branch_b=await self.spawn(key='branch-b')
        branch_c=await self.spawn(key='branch-c')
        # Set branch_a running and grand_a idle to exercise both active phases.
        self.instances[branch_a['id']]['state']='running'
        self.instances[grand_a['id']]['state']='idle'
        self.instances[great_a['id']]['state']='running'
        # Pre-existing independent holds on branch_b (paused) and branch_c (stopped).
        await self.post('/tools/control_ephemeral',{'id':branch_b['id'],'action':'pause'},self.actor_headers('librarian'))
        await self.post('/tools/control_ephemeral',{'id':branch_c['id'],'action':'stop'},self.actor_headers('librarian'))
        self.assertEqual(self.instances[branch_b['id']]['state'],'paused')
        self.assertEqual(self.instances[branch_c['id']]['state'],'stopped')

        # 1. Opt-in hereditary pause on persistent identity cascades to all active descendants.
        res=await service.control_identity(self.app['service'],'librarian','pause','op-herit-1',hereditary=True)
        self.assertTrue(res['hereditary'])
        self.assertEqual(set(res['cascaded']),{branch_a['id'],grand_a['id'],great_a['id']})
        for j in (branch_a,grand_a,great_a,branch_b):
            self.assertEqual(self.instances[j['id']]['state'],'paused')
        self.assertEqual(self.instances[branch_c['id']]['state'],'stopped')
        # Independent holds were NOT claimed by the cascade.
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            self.assertEqual(storage.require(db,'ephemera',branch_b['id']).get('inherited_holds'),None)
            self.assertEqual(storage.require(db,'ephemera',branch_c['id']).get('inherited_holds'),None)
            self.assertEqual(storage.require(db,'ephemera',great_a['id']).get('inherited_holds'),['identity:librarian'])

        # 2. Idempotent retry of the same operation ID after a simulated restart succeeds cleanly.
        restarted={**self.app['service'],'spawn_locks':{}}
        retry=await service.control_identity(restarted,'librarian','pause','op-herit-1',hereditary=True)
        self.assertTrue(retry['hereditary'])
        self.assertEqual(self.instances[branch_b['id']]['state'],'paused')

        # 3. Racing child created/admitted during active hereditary pause inherits the hold.
        racing_id='event_racing_during_hold'
        with storage.transaction(self.app['service']['root']) as db:
            storage.put(db,'ephemera',racing_id,{
                'id':racing_id,'origin':racing_id,'parent':'librarian','parent_job':branch_a['id'],
                'state':'active','admission':'pending','request':'req_race','compaction':True,
                'station':'home','backend':'local','options':{'station':{'id':'home'},'priority':1},
            })
        admitted=await service._admit_ephemeral(self.app['service'],racing_id,fail_on_hold=False)
        self.assertIsNone(admitted)
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            rrec=storage.require(db,'ephemera',racing_id)
            self.assertTrue(rrec.get('held'))
            self.assertIn('identity:librarian',rrec.get('inherited_holds') or ())

        # 4. Matching resume releases ONLY cascaded descendants; independent pause & stop remain held!
        resumed=await service.control_identity(restarted,'librarian','resume','op-resume-1')
        self.assertIn(branch_a['id'],resumed['resumed_descendants'])
        self.assertIn(grand_a['id'],resumed['resumed_descendants'])
        self.assertIn(great_a['id'],resumed['resumed_descendants'])
        for j in (branch_a,grand_a,great_a):
            self.assertNotEqual(self.instances[j['id']]['state'],'paused')
        self.assertEqual(self.instances[branch_b['id']]['state'],'paused')
        self.assertEqual(self.instances[branch_c['id']]['state'],'stopped')
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            self.assertEqual(storage.require(db,'ephemera',great_a['id']).get('inherited_holds'),None)
            self.assertEqual(storage.require(db,'ephemera',racing_id).get('inherited_holds'),None)

    @pytest.mark.usefixtures('persona_only')
    async def test_hereditary_pause_on_ephemeral_respects_sibling_boundaries_and_nested_holds(self):
        parent_a=await self.spawn(key='parent-a')
        child_a=await self.spawn(parent_a,'child-a')
        grand_a=await self.spawn(child_a,'grand-a')
        sibling=await self.spawn(key='sibling')
        # Non-hereditary default pause on parent_a does NOT pause child_a or grand_a.
        await self.post('/tools/control_ephemeral',{'id':parent_a['id'],'action':'pause'},self.actor_headers('librarian'))
        self.assertEqual(self.instances[parent_a['id']].get('state'),'paused')
        self.assertNotEqual(self.instances[child_a['id']].get('state'),'paused')
        self.assertNotEqual(self.instances[grand_a['id']].get('state'),'paused')
        await self.post('/tools/control_ephemeral',{'id':parent_a['id'],'action':'resume'},self.actor_headers('librarian'))
        # Opt-in hereditary pause on parent_a pauses child_a & grand_a, NOT sibling!
        paused=await self.post('/tools/control_ephemeral',
            {'id':parent_a['id'],'action':'pause','hereditary':True,'operation':'ep-herit-1'},
            self.actor_headers('librarian'))
        self.assertTrue(paused['hereditary'])
        self.assertEqual(set(paused['cascaded']),{child_a['id'],grand_a['id']})
        self.assertEqual(self.instances[child_a['id']].get('state'),'paused')
        self.assertEqual(self.instances[grand_a['id']].get('state'),'paused')
        self.assertNotEqual(self.instances[sibling['id']].get('state'),'paused')
        # Resuming parent_a releases child_a & grand_a cleanly.
        resumed=await self.post('/tools/control_ephemeral',
            {'id':parent_a['id'],'action':'resume','operation':'ep-resume-1'},
            self.actor_headers('librarian'))
        self.assertEqual(set(resumed['resumed_descendants']),{child_a['id'],grand_a['id']})
        self.assertNotEqual(self.instances[child_a['id']].get('state'),'paused')
        self.assertNotEqual(self.instances[grand_a['id']].get('state'),'paused')

    def test_cli_pause_hereditary_and_resume_payloads(self):
        from unittest.mock import patch
        import tempfile
        from pathlib import Path
        from cointos import cli as cointos_cli
        calls=[]
        def fake_call(url, token, path, payload=None):
            calls.append((path, payload))
            return {'ok': True}
        with tempfile.TemporaryDirectory() as tmp:
            tok=Path(tmp)/'token'; tok.write_text('secret')
            with patch.object(cointos_cli, 'call', side_effect=fake_call):
                for argv in (
                    ['cointos', 'pause', 'cointelamateur', '--token-file', str(tok)],
                    ['cointos', 'pause', 'cointelamateur', '--hereditary', '--id', 'op1', '--token-file', str(tok)],
                    ['cointos', 'pause', 'minmek', '--ephemeral', '--hereditary', '--token-file', str(tok)],
                    ['cointos', 'resume', 'cointelamateur', '--token-file', str(tok)],
                ):
                    with patch('sys.argv', argv):
                        cointos_cli.main()
        self.assertEqual(calls, [
            ('identities/cointelamateur/pause', {}),
            ('identities/cointelamateur/pause', {'id': 'op1', 'hereditary': True}),
            ('ephemera/minmek/pause', {'hereditary': True}),
            ('identities/cointelamateur/resume', {}),
        ])

    async def test_ephemeral_inbox_avoids_per_event_ephemera_table_scan(self):
        from unittest.mock import patch
        child=await self.spawn(key='inbox-child')
        service.publish(self.app['service'],{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':child['id'],'text':'hello child'}},'operator')
        service.publish(self.app['service'],{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':'librarian','text':'other message'}},'operator')
        orig_objects = storage.objects
        ephemera_scans = []
        def guarded_objects(db, kind):
            if kind == 'ephemera':
                ephemera_scans.append(kind)
            return orig_objects(db, kind)
        with patch.object(storage, 'objects', side_effect=guarded_objects):
            msgs = await self.post('/tools/inbox', {'after': 0}, self.child_headers(child))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['payload']['text'], 'hello child')
        self.assertEqual(ephemera_scans, [])

    async def test_transient_scheduler_unavailability_returns_retryable_503_and_preserves_idempotent_replay_and_holds(self):
        import urllib.error
        from unittest.mock import patch
        from cointos import mcp as cointos_mcp
        child=await self.spawn(key='sched-503-child')
        # 1. While scheduler refuses connections, tool call returns structured retryable 503 (not 500).
        async def refused(*_args, **_kwargs):
            raise urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))
        with patch.object(service, 'runtime', side_effect=refused):
            async with self.http.post(
                self.url + '/tools/send_message',
                json={'id': 'msg-op-503', 'to': 'librarian', 'text': 'hello across restart'},
                headers=self.child_headers(child),
            ) as resp:
                self.assertEqual(resp.status, 503)
                self.assertEqual(resp.headers.get('Retry-After'), '2')
                err = await resp.json()
                self.assertEqual(err['code'], 'scheduler_unavailable')
                self.assertTrue(err['retryable'])
        # 2. Once scheduler returns, replaying the same operation ID succeeds once and deduplicates on repeat.
        first = await self.post(
            '/tools/send_message',
            {'id': 'msg-op-503', 'to': 'librarian', 'text': 'hello across restart'},
            self.child_headers(child),
        )
        second = await self.post(
            '/tools/send_message',
            {'id': 'msg-op-503', 'to': 'librarian', 'text': 'hello across restart'},
            self.child_headers(child),
        )
        self.assertTrue(first['accepted'])
        self.assertEqual(first['id'], second['id'])
        # 3. Real hold on the child itself is still enforced after scheduler recovery.
        self.instances[child['id']]['state'] = 'paused'
        await self.post(
            '/tools/send_message',
            {'id': 'msg-op-held', 'to': 'librarian', 'text': 'must stay blocked'},
            self.child_headers(child),
            status=400,
        )
        # 4. MCP client retries structured HTTP 503 scheduler_unavailable with the same durable operation ID.
        seen_ids = []
        def fake_call(_url, _tok, _action, args, timeout=30):
            seen_ids.append(args['id'])
            if len(seen_ids) == 1:
                raise ValueError('HTTP 503: scheduler temporarily unavailable: connection refused')
            return {'id': args['id'], 'accepted': True}
        with patch.object(cointos_mcp, 'call', side_effect=fake_call), \
             patch.object(cointos_mcp.time, 'sleep'):
            out = cointos_mcp._call_with_connect_retry(
                'http://127.0.0.1:4222', 'tok', 'tools/send_message',
                {'id': 'durable-op-1', 'to': 'librarian', 'text': 'hi'}, timeout=10,
            )
        self.assertEqual(out, {'id': 'durable-op-1', 'accepted': True})
        self.assertEqual(seen_ids, ['durable-op-1', 'durable-op-1'])

    async def test_target_only_parent_pause_allows_child_revival_on_delivery_while_hereditary_pause_blocks_it(self):
        from cointos import lifecycle
        child=await self.spawn(key='revive-under-pause')
        self.transcripts[child['id']]={'format':'opencode.projected.v1','data':{'info':{'id':'g'},'messages':[{'text':'prior turn'}]}}
        await self.post('/tools/complete_job',{'result':'done'},self.child_headers(child))
        # Target-only pause on persistent parent Coin.
        await service.control_identity(self.app['service'],'librarian','pause','op-tp-1')
        ev=service.publish(self.app['service'],{'stream':'agent.messages','type':'message.sent',
            'payload':{'to':child['id'],'text':'new prefill task'}},'operator')
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            dels=[dict(r) for r in db.execute('SELECT * FROM deliveries WHERE event=?',(ev['id'],))]
        self.assertEqual(len(dels),1)
        await service.deliver(self.app['service'],dels[0])
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            self.assertEqual(storage.require(db,'identities','librarian')['state'],'paused')
            self.assertEqual(db.execute('SELECT status FROM deliveries WHERE id=?',(dels[0]['id'],)).fetchone()['status'],'accepted')
            revived=lifecycle.current_job(db,storage.require(db,'ephemera',child['id']))
        self.assertNotEqual(revived['id'],child['id'])
        # Under hereditary pause on the parent Coin, revival IS blocked.
        self.transcripts[revived['id']]={'format':'opencode.projected.v1','data':{'info':{'id':'g2'},'messages':[{'text':'prior turn 2'}]}}
        await self.post('/tools/complete_job',{'result':'done2'},self.child_headers(revived))
        await service.control_identity(self.app['service'],'librarian','pause','op-hp-1',hereditary=True)
        with self.assertRaises(ValueError) as ctx:
            await service.revive_ephemeral(self.app['service'],'librarian',{'id':revived['id'],'operation':'rev-blocked'})
        self.assertIn('identity hold prevents job revival',str(ctx.exception))
        # Also verify lifecycle._ephemeral_parent_blocked matches the same contract for exhaustion respawn.
        with contextlib.closing(storage.connect(self.app['service']['root'])) as db:
            ident=storage.require(db,'identities','librarian')
            self.assertTrue(lifecycle._ephemeral_parent_blocked(db,ident,revived))
            self.assertFalse(lifecycle._ephemeral_parent_blocked(db,{**ident,'hereditary_pause':False},revived))
            self.assertTrue(lifecycle._ephemeral_parent_blocked(db,{**ident,'state':'stopped','hereditary_pause':False},revived))

    async def test_optional_and_unknown_parameters_warn_and_retain_defaults(self):
        import io
        from contextlib import redirect_stderr
        from cointos_scheduler import throughput as sched_throughput
        # 1. throughput.Meter retains DEFAULT_TAU_SECONDS and warns on unusable tau_seconds.
        buf = io.StringIO()
        with redirect_stderr(buf):
            meter = sched_throughput.Meter(tau_seconds=-5)
        self.assertEqual(meter.tau, sched_throughput.DEFAULT_TAU_SECONDS)
        self.assertIn('ignoring unusable tau_seconds', buf.getvalue())
        # 2. inbox with unusable optional after=-5 warns and defaults to 0, returning messages.
        child = await self.spawn(key='defaults-child')
        service.publish(self.app['service'], {'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': child['id'], 'text': 'hello default'}}, 'operator')
        buf = io.StringIO()
        with redirect_stderr(buf):
            msgs = await self.post('/tools/inbox', {'after': -5}, self.child_headers(child))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['payload']['text'], 'hello default')
        self.assertIn('ignoring unusable inbox after', buf.getvalue())
        # 3. list_backends ignores unknown extra keys and unusable optional flags instead of failing.
        buf = io.StringIO()
        with redirect_stderr(buf):
            backends = await self.post('/tools/list_backends',
                {'extra_hint': 'ignored', 'compaction': 'not-a-bool', 'budget': 'nope'},
                self.actor_headers('librarian'))
        self.assertIsInstance(backends, list)
        self.assertIn('ignoring unknown backend lookup argument', buf.getvalue())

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
