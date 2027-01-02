"""Mutation acknowledgements do not echo retained content or misreport accepted effects."""
import contextlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from cointos import service, storage


class MutationReceipts(unittest.IsolatedAsyncioTestCase):
    async def test_mutations_return_metadata_while_explicit_reads_retain_content(self):
        with tempfile.TemporaryDirectory() as temp:
            state={'root':storage.initialize(Path(temp)/'events'),'url':'http://generated','token':'generated','config':{}}
            actor={'identity':'agent','execution':'execution','ephemeral':False}
            with storage.transaction(state['root']) as db:
                storage.put(db,'identities','agent',{'id':'agent','instance':'execution','state':'active','station':'desk','definition':{},'publish':['*']})
                storage.put(db,'stations','desk',{'id':'desk','directory':temp,'tools':[]})
                for stream in ('agent.messages','files'):storage.put(db,'streams',stream,{'id':stream})
                storage.put(db,'obligations','obligation',{'id':'obligation','identity':'agent','state':'open','original_context':'GENERATED_CONTENT'*12000})
            async def runtime(svc,path,body=None):return {'instance':{'id':'execution'},'phase':'idle','revision':1,'requests':[]}
            text='GENERATED_CONTENT'*12000
            with patch.object(service,'runtime',runtime):
                message=await service.tool(state,actor,'send_message',{'to':'agent','text':text})
                emitted=await service.tool(state,actor,'emit_event',{'stream':'files','type':'generated','payload':{'context':text}})
                scheduled=await service.tool(state,actor,'schedule_event',{'id':'large','message':text,'every_seconds':60})
                cancelled=await service.tool(state,actor,'cancel_schedule',{'id':'large'})
                finished=await service.tool(state,actor,'finish_obligation',{'id':'obligation'})
                inbox=await service.tool(state,actor,'inbox',{})
            for receipt in (message,emitted,scheduled,cancelled,finished):
                self.assertLess(len(json.dumps(receipt)),512);self.assertNotIn('GENERATED_CONTENT',json.dumps(receipt))
            self.assertTrue(message['ok']);self.assertTrue(message['accepted']);self.assertEqual(message['delivery'],'queued')
            self.assertEqual(inbox[0]['payload']['text'],text)
            with contextlib.closing(storage.connect(state['root'])) as db:
                self.assertEqual(storage.events(db,'files')[0]['payload']['context'],text)
                self.assertEqual(storage.require(db,'sources',scheduled['id'])['message'],text)
                self.assertEqual(storage.require(db,'obligations','obligation')['original_context'],text)
            self.assertFalse(cancelled['enabled']);self.assertEqual(finished['state'],'finished')

    async def test_receipt_publication_failure_does_not_turn_accepted_provider_effect_into_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            state={'root':storage.initialize(Path(temp)/'events'),'url':'http://generated','token':'generated',
                   'config':{'tool_providers':{'fixture':{'module':'generated_provider','receipt_stream':'missing'}}}}
            actor={'identity':'agent','execution':'execution','ephemeral':False};effects=[]
            with storage.transaction(state['root']) as db:
                storage.put(db,'identities','agent',{'id':'agent','instance':'execution','state':'active','station':'desk','definition':{'tool_providers':['fixture']}})
                storage.put(db,'stations','desk',{'id':'desk','directory':temp,'tools':[]})
            def effect(*args):effects.append(True);return {'ok':True,'result':{'message_id':7}}
            adapter=SimpleNamespace(catalog=lambda config:[{'name':'generated_effect'}],call=effect,
                events=lambda *args:[{'type':'generated.delivered','payload':{}}])
            async def runtime(svc,path,body=None):return {'instance':{'id':'execution'},'phase':'idle','revision':1,'requests':[]}
            with patch.object(service,'runtime',runtime),patch.object(service.importlib,'import_module',return_value=adapter):
                result=await service.tool(state,actor,'generated_effect',{})
            self.assertEqual(effects,[True]);self.assertTrue(result['ok']);self.assertEqual(result['result']['message_id'],7)
            self.assertIn('do not repeat',result['receipt_warning']);self.assertEqual(result['receipt_error'],'KeyError')

    async def test_provider_uses_observed_grants_and_catalog_adds_owned_folder_without_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            root=storage.initialize(Path(temp)/'events');folder=Path(temp)/'own'
            state={'root':root,'url':'http://generated','token':'generated','config':{'tool_providers':{'fixture':{'module':'generated_provider'}}}}
            actor={'identity':'agent','execution':'execution','ephemeral':False};bindings=[]
            with storage.transaction(root) as db:
                storage.put(db,'identities','agent',{'id':'agent','instance':'execution','state':'active','station':'desk','private_tree':str(folder/'.knowledge'),'definition':{'tool_providers':['fixture']}})
                storage.put(db,'stations','desk',{'id':'desk','directory':temp,'tools':[]})
            def bind(config,station):bindings.append(station);return config
            adapter=SimpleNamespace(bind=bind,catalog=lambda config:[{'name':'generated_effect'}],call=lambda *args:{'ok':True})
            async def observed(*args):return {'instance':{'id':'execution','station':{'directory':temp,'knowledge_write':[str(folder)]}},'phase':'idle','revision':1,'requests':[]}
            async def forbidden(*args):raise AssertionError('catalog must not wait for runtime')
            with patch.object(service.importlib,'import_module',return_value=adapter):
                with patch.object(service,'runtime',observed):await service.tool(state,actor,'generated_effect',{})
                self.assertEqual(bindings[-1]['knowledge_write'],[str(folder)])
                with patch.object(service,'runtime',forbidden):await service.tool(state,actor,'catalog',{})
                self.assertIn(str(folder),bindings[-1]['knowledge_write'])
