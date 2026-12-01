"""Scripted native recovery must observe the new execution, never old terminal state."""
import pytest
import asyncio,contextlib,tempfile,unittest
from pathlib import Path
from aiohttp import web
from cointos_scheduler import service,store,execution_status
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk

pytestmark = pytest.mark.slow

class NativeRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_failed_provider_turn_resumes_in_same_native_session(self):
        if not (Path.home()/'.opencode/bin/opencode').is_file():self.skipTest('native unavailable')
        with tempfile.TemporaryDirectory(prefix='generated-native-recovery-') as temp:
            root=Path(temp);workspace=root/'work';workspace.mkdir();calls=[]
            async def provider(request):
                calls.append(await request.json())
                if len(calls)==1:return web.json_response({'error':{'message':'generated temporary rejection'}},status=400)
                return web.Response(body=chunk({'role':'assistant','content':'Generated recovery finished.'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            upstream=web.Application();upstream.router.add_post('/v1/chat/completions',provider);pr,pu=await start(upstream)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'hosted','url':pu+'/v1','model':'fixture'}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app);svc=app['service'];svc['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':svc['config']})
            try:
                instance=service.create(svc,{'id':'recover','backend':'fixture','station':{'directory':str(workspace),'tools':[]}})
                service.submit_input(svc,'recover',{'id':'original','text':'Generated original request.'})
                for _ in range(300):
                    with contextlib.closing(store.connect(root/'state')) as db:status=execution_status.snapshot(db,'recover')
                    if status['phase']=='interrupted':break
                    await asyncio.sleep(.02)
                # A historical queued-stop hint cannot veto recovery of a turn now interrupted.
                with store.transaction(root/'state') as db:
                    request=store.require(db,'requests','original');request['cancelled_from']='queued';store.put(db,'requests','original',request)
                await service.control(svc,'recover','resume')
                for _ in range(400):
                    with contextlib.closing(store.connect(root/'state')) as db:
                        current=store.require(db,'instances','recover');req=store.require(db,'requests','original')
                    if req['state']=='complete':break
                    await asyncio.sleep(.02)
                self.assertEqual(req['state'],'complete')
                self.assertEqual(current['session'],instance['session'])
                self.assertGreaterEqual(len(calls),2)
                self.assertEqual(sum(m.get('content')=='Generated original request.' for m in calls[-1]['messages']),1)
            finally:
                await service.control(svc,'recover','delete');await runner.cleanup();await pr.cleanup()
