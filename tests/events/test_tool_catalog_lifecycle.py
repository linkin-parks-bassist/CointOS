"""MCP discovery enables worker startup; operation permissions remain lifecycle-gated."""
import tempfile
import unittest
from unittest.mock import AsyncMock,patch
from agent_events import service,storage as dbs


class ToolCatalogLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='generated-tool-catalog-')
        self.root=dbs.initialize(self.temp.name)
        self.service={'root':self.root,'config':{}}
        self.identity={'id':'generated','instance':'current','state':'active','station':'station',
                       'definition':{'tool_providers':[]}}
        self.actor={'identity':'generated','execution':'current','ephemeral':False}
        with dbs.transaction(self.root) as db:
            dbs.put(db,'identities','generated',self.identity)
            dbs.put(db,'stations','station',{'id':'station','tools':[]})

    def tearDown(self):self.temp.cleanup()

    def state(self,value):
        with dbs.transaction(self.root) as db:
            dbs.put(db,'identities','generated',{**self.identity,'state':value})

    async def test_current_execution_catalog_is_available_during_startup_and_recovery(self):
        with patch.object(service.execution_state,'snapshot',new=AsyncMock(side_effect=AssertionError('discovery queried execution readiness'))) as snapshot:
            for state in ('creating','reconfiguring','active','paused','stopped'):
                self.state(state)
                catalog=await service.tool(self.service,self.actor,'catalog',{})
                self.assertIn('send_message',{tool['name'] for tool in catalog})
                self.assertEqual(await service.tool(self.service,self.actor,'provider_tools',{}),[])
            snapshot.assert_not_called()

    async def test_catalog_does_not_authorize_operations_or_retired_credentials(self):
        with patch.object(service.execution_state,'snapshot',new=AsyncMock(return_value={'phase':'interrupted'})):
            with self.assertRaisesRegex(ValueError,'not active in runtime'):
                await service.tool(self.service,self.actor,'send_message',{'to':'user','text':'Generated request'})
        self.state('reconfiguring')
        with self.assertRaisesRegex(ValueError,'inactive'):
            await service.tool(self.service,self.actor,'send_message',{'to':'user','text':'Generated request'})
        with self.assertRaisesRegex(ValueError,'retired'):
            await service.tool(self.service,{**self.actor,'execution':'old'},'catalog',{})
        self.state('deleted')
        with self.assertRaisesRegex(ValueError,'inactive'):
            await service.tool(self.service,self.actor,'catalog',{})

    async def test_disjoint_telegram_file_grant_does_not_hide_message_tools(self):
        from pathlib import Path
        with dbs.transaction(self.root) as db:
            identity={**self.identity,'state':'reconfiguring','definition':{'tool_providers':['telegram']}}
            dbs.put(db,'identities','generated',identity)
            dbs.put(db,'stations','station',{'id':'station','directory':str(Path(self.temp.name)/'new'),'tools':[]})
        self.service['config']['tool_providers']={'telegram':{'module':'agent_events.telegram','file_root':str(Path(self.temp.name)/'old'),'user_id':1,'chat_id':1}}
        with patch.object(service.execution_state,'snapshot',new=AsyncMock(side_effect=AssertionError('catalog queried runtime'))):
            catalog=await service.tool(self.service,self.actor,'catalog',{})
        names={tool['name'] for tool in catalog}
        self.assertIn('send_message',names)
        self.assertIn('telegram_sendMessage',names)
