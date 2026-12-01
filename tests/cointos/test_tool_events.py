"""Actor-readable catalog metadata stays separate from private event streams."""
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from aiohttp import web, ClientSession
from cointos import service, storage as dbs, mcp
from tests.cointos.test_events import start


class ToolEvents(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='generated-tool-events-')
        self.root=dbs.initialize(self.temporary.name)
        self.state={'root':self.root,'config':{'poll_seconds':999},'token':'generated-admin',
                    'closing':False,'wake':asyncio.Event()}
        with dbs.transaction(self.root) as db:
            dbs.put(db,'identities','owner',{'id':'owner','instance':'execution','state':'active','station':'station','backend_location':'local',
                'definition':{'agent_tools':['*'],'tool_providers':[]},'publish':['*']})
            dbs.put(db,'actors','execution',{'identity':'owner','execution':'execution','ephemeral':False})
            dbs.put(db,'stations','station',{'id':'station','directory':str(self.root),'tools':[]})
        app=web.Application();app['service']=self.state;app.router.add_route('*','/{tail:.*}',service.handle)
        self.runner,self.url=await start(app)
        self.http=ClientSession()
        self.headers={'Authorization':'Bearer '+service.tool_token(self.state,'execution')}

    async def asyncTearDown(self):
        self.state['closing']=True;service._notify_event(self.state)
        await self.http.close();await self.runner.cleanup();self.temporary.cleanup()

    async def version(self):
        # The production catalog version is cached for 30s; these tests check change
        # detection itself, so each probe recomputes.
        self.state.pop('_tool_catalog_cache',None)
        async with self.http.post(self.url+'/tools/version',headers=self.headers,json={}) as response:
            self.assertEqual(response.status,200)
            return await response.json()

    async def test_canonical_changes_emit_once_credentials_do_not_and_private_events_stay_private(self):
        baseline=await self.version();self.assertEqual(baseline,await self.version())
        self.state['config']['tool_providers']={'telegram':{'module':'cointos.telegram','token_env':'GENERATED_ALPHA'}}
        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','owner');owner['definition']['tool_providers']=['telegram']
            dbs.put(db,'identities','owner',owner)
        changed=await self.version();self.assertNotEqual(changed['version'],baseline['version'])
        self.assertGreater(changed['seq'],baseline['seq'])
        self.state['config']['tool_providers']['telegram']['token_env']='GENERATED_BETA'
        self.assertEqual(changed,await self.version())
        async with self.http.get(self.url+'/events?stream=system.tools',headers=self.headers) as response:
            self.assertEqual(response.status,200)
            events=await response.json();self.assertEqual(len(events),2)
            self.assertTrue(all(event['type']=='tools.changed' for event in events))
            self.assertTrue(all(set(event['payload'])=={'version'} for event in events))
        for path in ('/events','/events?stream=agent.messages'):
            async with self.http.get(self.url+path,headers=self.headers) as response:self.assertEqual(response.status,401)

    async def test_system_defaults_opt_out_and_actor_birth_does_not_emit_catalog_change(self):
        baseline=await self.version()
        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','owner')
            job={'id':'child','parent':'owner','origin':'child','station':'station','state':'idle',
                'options':{'agent_tools':['send_message']}}
            dbs.put(db,'ephemera','child',job)
            service.ensure_system_subscriptions(db,job,ephemeral=True)
            defaults=[row for row in dbs.objects(db,'subscriptions') if row.get('system_default')]
            self.assertEqual(len(defaults),0)
        self.assertEqual(baseline,await self.version())
        actor={'identity':'owner','execution':'execution','ephemeral':False}
        service.event_subscriptions(self.state,actor,{'streams':['system.tools']},remove=True)
        with dbs.transaction(self.root) as db:
            service.ensure_system_subscriptions(db)
            self.assertFalse(any(row['stream']=='system.tools' and row.get('enabled',True) for row in dbs.objects(db,'subscriptions')))
        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','owner');owner['publish']=[];dbs.put(db,'identities','owner',owner)
        service.event_subscriptions(self.state,actor,{'streams':['system.tools']})
        with dbs.transaction(self.root) as db:
            own=[row for row in dbs.objects(db,'subscriptions') if row['stream']=='system.tools' and not row.get('execution')]
            self.assertEqual(len(own),1);self.assertTrue(own[0]['enabled'])
        service.event_subscriptions(self.state,actor,{'streams':['system.tools']},remove=True)
        service.save_object(self.state,'streams',{'id':'system.generated','system':True,'public_metadata':True})
        service.save_object(self.state,'streams',{'id':'agent.lifecycle.private','system':True})
        with dbs.transaction(self.root) as db:
            rows=dbs.objects(db,'subscriptions')
            self.assertEqual(sum(row['stream']=='system.generated' for row in rows),2)
            self.assertFalse(any(row['stream']=='agent.lifecycle.private' for row in rows))
        extra={'name':'new_generated_tool','description':'Generated','inputSchema':{'type':'object'}}
        with patch.object(mcp,'TOOLS',[*mcp.TOOLS,extra]):
            changed=await self.version()
            with dbs.transaction(self.root) as db:
                recipients=[dict(row) for row in db.execute('SELECT d.target,d.subscription FROM deliveries d JOIN events e ON e.id=d.event WHERE e.seq=?',(changed['seq'],))]
                self.assertEqual(len(recipients),0)  # catalog metadata never wakes models by default

    async def test_actor_sse_replays_catalog_change_after_baseline_cursor(self):
        baseline=await self.version()
        extra={'name':'generated_new_tool','description':'Generated declaration','inputSchema':{'type':'object'}}
        with patch.object(mcp,'TOOLS',[*mcp.TOOLS,extra]):
            changed=await self.version()
            async with self.http.get(self.url+'/events?stream=system.tools&after='+str(baseline['seq'])+'&follow=1',headers=self.headers) as response:
                self.assertEqual(response.status,200)
                async def frame_line():
                    # Skip SSE comments (keepalives) and blank separators.
                    while True:
                        line=await response.content.readline()
                        if line.strip() and not line.startswith(b':'):return line
                first=await frame_line()
                second=await frame_line()
                self.assertEqual(first.decode().strip(),'id: '+str(changed['seq']))
                self.assertTrue(second.startswith(b'data: '))
                response.close()
