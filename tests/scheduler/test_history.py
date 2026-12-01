import pytest
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from aiohttp import web
from cointos_scheduler import service, store, worker
from tests.scheduler.test_runtime import start

pytestmark = pytest.mark.slow


class History(unittest.IsolatedAsyncioTestCase):
    async def test_native_import_retains_exact_messages_without_execution(self):
        if not (Path.home()/'.opencode/bin/opencode').exists():
            self.skipTest('pinned native runner absent')
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); work=root/'work';work.mkdir();calls=[]
            async def upstream(request):
                calls.append(await request.json())
                return web.Response(text='data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop","index":0}]}\n\ndata: [DONE]\n\n',content_type='text/event-stream')
            source=web.Application();source.router.add_post('/v1/chat/completions',upstream)
            source_runner,url=await start(source)
            config={'backends':{'fixture':{'mode':'request','location':'hosted','url':url+'/v1','model':'fixture','context':8192,'output':1000}}}
            app=service.application(root/'state',config,'http://placeholder');runner,controller=await start(app)
            app['service']['url']=controller;store.atomic_json(root/'state/controller.json',{'url':controller,'config':app['service']['config']})
            try:
                seed={'format':'openai-text.v1','messages':[{'role':'user','content':'Remember migration-marker','at':1},{'role':'assistant','content':'Recorded migration-marker','at':2}]}
                instance=service.create(app['service'],{'id':'imported','backend':'fixture','history':seed,'station':{'directory':str(work),'tools':[]}})
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    with contextlib.closing(store.connect(root/'state')) as db: current=store.require(db,'instances','imported')
                    if current.get('history_imported'):break
                    await asyncio.sleep(.05)
                else:
                    self.fail(str(current)+'\n'+(root/'state/instances/imported/worker.log').read_text())
                self.assertEqual(calls,[])
                password=(root/'state/instances/imported/password').read_text()
                imported=await asyncio.to_thread(worker.history,current['server_url'],password,current['session'])
                self.assertEqual(imported[0]['text'],seed['messages'][0]['content'])
                self.assertEqual(imported[1]['content'][0]['text'],seed['messages'][1]['content'])
                service.submit(app['service'],'imported',{'id':'new','text':'What was remembered?'})
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    with contextlib.closing(store.connect(root/'state')) as db: request=store.require(db,'requests','new')
                    if request['state']=='complete':break
                    await asyncio.sleep(.05)
                self.assertEqual(request['state'],'complete')
                self.assertIn('Remember migration-marker',json.dumps(calls[0]['messages']))
            finally:
                await service.control(app['service'],'imported','delete');await runner.cleanup();await source_runner.cleanup()
