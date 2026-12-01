import pytest
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from aiohttp import web, ClientSession
from cointos_scheduler import service, store
from tests.scheduler.test_runtime import start


def chunk(delta=None, finish=None):
    return ('data: '+json.dumps({'id':'generated','object':'chat.completion.chunk','model':'fixture',
        'choices':[{'index':0,'delta':delta or {},'finish_reason':finish}]})+'\n\n').encode()


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, location, tool=False):
        with tempfile.TemporaryDirectory() as temporary:
            first=asyncio.Event();release=asyncio.Event();natural_finish=asyncio.Event()
            async def upstream(request):
                response=web.StreamResponse(headers={'Content-Type':'text/event-stream'});await response.prepare(request)
                delta={'tool_calls':[{'index':0,'id':'tool','type':'function','function':{'name':'fixture','arguments':'{'}}]} if tool else {'content':'unfinished output'}
                await response.write(chunk(delta));first.set();await release.wait()
                await response.write(chunk({'tool_calls':[{'index':0,'function':{'arguments':'"x":1}'}}]} if tool else {'content':' still unfinished'}))
                if tool:
                    await response.write(chunk(finish='tool_calls'));await response.write(b'data: [DONE]\n\n')
                else:
                    await natural_finish.wait()
                    with contextlib.suppress(ConnectionError):await response.write(chunk(finish='stop'));await response.write(b'data: [DONE]\n\n')
                return response
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream)
            provider_runner,provider_url=await start(provider)
            app=service.application(Path(temporary)/'state',{'backends':{'fixture':{'location':location,'mode':'request','model':'fixture','url':provider_url+'/v1'}}},'http://generated')
            runner,url=await start(app)
            try:
                with patch.object(service,'ensure_worker'):
                    instance=service.create(app['service'],{'id':'fixture','backend':'fixture','station':{'directory':temporary,'tools':[]}})
                    root=service.submit_input(app['service'],'fixture',{'id':'root','text':'initial'})
                    with store.transaction(app['service']['root']) as db:
                        value=store.require(db,'instances','fixture');value['active_request']='root';store.put(db,'instances','fixture',value)
                        value=store.require(db,'requests','root');value['state']='running';store.put(db,'requests','root',value)
                    async with ClientSession() as http:
                        async def consume():
                            async with http.post(url+'/v1/chat/completions',json={'stream':True,'messages':[{'role':'user','content':'initial'}]},
                                headers={'Authorization':'Bearer '+service.instance_token(app['service'],'fixture')}) as response:return await response.text()
                        task=asyncio.create_task(consume());await asyncio.wait_for(first.wait(),5)
                        incoming=service.submit_input(app['service'],'fixture',{'id':'incoming','text':'plain event text'})
                        self.assertNotIn('message',incoming)
                        with store.transaction(app['service']['root']) as db:
                            value=store.require(db,'requests','incoming');value.update(state='running',admitted_at=time.time());store.put(db,'requests','incoming',value)
                        release.set()
                        if location=='hosted':
                            await asyncio.sleep(.03);self.assertFalse(task.done());natural_finish.set()
                        text=await asyncio.wait_for(task,5)
                        if location=='local' and not tool:
                            self.assertFalse(natural_finish.is_set());self.assertIn('[DONE]',text)
                        if tool:
                            self.assertIn('tool_calls',text);self.assertNotIn('runtime-context-injection',text)
                        with contextlib.closing(store.connect(app['service']['root'])) as db:
                            yielded=[e for e in store.events(db,'fixture') if e['kind']=='context.injected']
                        self.assertEqual(bool(yielded),location=='local' and not tool)
            finally:
                release.set();natural_finish.set();await runner.cleanup();await provider_runner.cleanup()

    async def test_local_text_does_not_wait_for_natural_completion(self):await self.exercise('local')
    async def test_local_tool_call_fragments_are_not_cut(self):await self.exercise('local',tool=True)
    async def test_hosted_keeps_provider_response_boundary(self):await self.exercise('hosted')


@pytest.mark.slow
class NativeInjection(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless((Path.home()/'.opencode/bin/opencode').is_file(),'native OpenCode unavailable')
    async def exercise_native(self, reasoning=False):
        with tempfile.TemporaryDirectory(prefix='native-injection-') as temporary:
            root=Path(temporary);workspace=root/'work';workspace.mkdir()
            first=asyncio.Event();release=asyncio.Event();natural_finish=asyncio.Event();received=[]
            async def upstream(request):
                body=await request.json();received.append(body)
                if len(received)>1:
                    return web.Response(body=chunk({'role':'assistant','content':'New context observed.'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
                response=web.StreamResponse(headers={'Content-Type':'text/event-stream'});await response.prepare(request)
                await response.write(chunk({'role':'assistant',('reasoning_content' if reasoning else 'content'):'Unfinished thought and output'}));first.set()
                await release.wait()
                with contextlib.suppress(ConnectionError):await response.write(chunk({('reasoning_content' if reasoning else 'content'):' interrupted here'}))
                await natural_finish.wait()
                with contextlib.suppress(ConnectionError):await response.write(chunk(finish='stop'));await response.write(b'data: [DONE]\n\n')
                return response
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream)
            provider_runner,provider_url=await start(provider)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'local','model':'fixture','url':provider_url+'/v1','context':131072,'output':32768}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app);app['service']['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':app['service']['config']})
            try:
                service.create(app['service'],{'id':'native','backend':'fixture','station':{'directory':str(workspace),'tools':[]}})
                service.submit_input(app['service'],'native',{'id':'root','text':'initial task','context':{'version':1,'instructions':'generated persona','history':[]}})
                await asyncio.wait_for(first.wait(),10)
                service.submit_input(app['service'],'native',{'id':'event','text':'Something happened: generated event.'})
                for _ in range(200):
                    with contextlib.closing(store.connect(root/'state')) as db:value=store.require(db,'requests','event')
                    if value.get('admitted_at'):break
                    await asyncio.sleep(.02)
                self.assertTrue(value.get('admitted_at'));release.set()
                for _ in range(400):
                    with contextlib.closing(store.connect(root/'state')) as db:
                        a=store.require(db,'requests','root');b=store.require(db,'requests','event')
                    if a['state']=='complete' and b['state']=='complete':break
                    await asyncio.sleep(.02)
                self.assertEqual((a['state'],b['state']),('complete','complete'))
                self.assertFalse(natural_finish.is_set())
                users=[m['content'] for m in received[-1]['messages'] if m['role']=='user']
                self.assertEqual(users,['initial task','Something happened: generated event.'])
                if 'Unfinished thought' not in json.dumps(received[-1]['messages']):
                    with contextlib.closing(store.connect(root/'state')) as db: instance=store.require(db,'instances','native')
                    from cointos_scheduler import worker
                    exported=await asyncio.to_thread(worker.history,instance['server_url'],(root/'state/instances/native/password').read_text(),instance['session'])
                    self.fail('generated transcript: '+json.dumps(exported))
            finally:
                release.set();natural_finish.set()
                await service.control(app['service'],'native','delete')
                await runner.cleanup();await provider_runner.cleanup()

    async def test_native_local_output_interrupted_and_plain_event_inserted(self):
        await self.exercise_native()

    async def test_native_local_reasoning_interrupted_and_preserved(self):
        await self.exercise_native(reasoning=True)
