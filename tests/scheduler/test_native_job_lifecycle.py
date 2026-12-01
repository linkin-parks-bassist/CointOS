"""Real native job completion with queued input and an explicit pause race."""
import pytest
import asyncio
import contextlib
from pathlib import Path
import tempfile
import unittest
from aiohttp import web
from cointos_scheduler import service,store,execution_status
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk

pytestmark = pytest.mark.slow

class NativeJobs(unittest.IsolatedAsyncioTestCase):
    async def exercise(self,pause=False):
        if not (Path.home()/'.opencode/bin/opencode').is_file():self.skipTest('native runner unavailable')
        with tempfile.TemporaryDirectory(prefix='generated-native-job-') as temporary:
            root=Path(temporary);work=root/'work';work.mkdir();first=asyncio.Event();release=asyncio.Event();calls=[]
            async def upstream(request):
                calls.append(await request.json())
                if len(calls)==1:first.set();await release.wait()
                return web.Response(body=chunk({'role':'assistant','content':'Generated job response.'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream);pr,pu=await start(provider)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'hosted','url':pu+'/v1','model':'fixture','context':131072,'output':1024}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app)
            app['service']['url']=url;store.atomic_json(root/'state/controller.json',{'url':url,'config':app['service']['config']})
            try:
                service.create(app['service'],{'id':'job','lifetime':'job','backend':'fixture','station':{'directory':str(work),'tools':[]}})
                service.submit_input(app['service'],'job',{'id':'root','text':'Generated original job.'})
                await asyncio.wait_for(first.wait(),10)
                if pause:await service.control(app['service'],'job','pause')
                else:service.submit_input(app['service'],'job',{'id':'queued','text':'Generated queued event.','mode':'queue'})
                release.set()
                for _ in range(400):
                    with contextlib.closing(store.connect(root/'state')) as db:observed=execution_status.snapshot(db,'job')
                    if observed['phase']=='complete':break
                    await asyncio.sleep(.025)
                self.assertEqual(observed['phase'],'complete',str(observed))
                self.assertEqual(observed['instance']['state'],'complete')
                self.assertTrue(all(r['state']=='complete' for r in observed['requests']))
                if not pause:
                    self.assertEqual(len(calls),2)
                    self.assertTrue(any(m.get('content')=='Generated queued event.' for m in calls[-1]['messages']))
                await asyncio.sleep(.06)
                with contextlib.closing(store.connect(root/'state')) as db:
                    self.assertFalse(any(e['kind']=='daemon.died' for e in store.events(db,'job')))
            finally:
                release.set();await service.control(app['service'],'job','delete');await runner.cleanup();await pr.cleanup()
    async def test_queued_input_finishes_before_job_is_retired(self):await self.exercise()
    async def test_finishing_during_pause_is_terminal_without_false_worker_death(self):await self.exercise(pause=True)
