"""Explicit jobs survive assistant turns, wait for events, and finish authoritatively."""
import pytest
import asyncio
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from aiohttp import ClientSession, web
from cointos_scheduler import service, store, execution_status
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk


@pytest.mark.slow  # drives a real native OpenCode worker
class ExplicitJobs(unittest.IsolatedAsyncioTestCase):
    async def test_actual_native_two_turn_wait_and_explicit_completion(self):
        with tempfile.TemporaryDirectory(prefix='generated-explicit-job-') as temporary:
            root=Path(temporary);work=root/'work';work.mkdir();calls=[]
            async def upstream(request):
                calls.append(await request.json())
                return web.Response(body=chunk({'role':'assistant','content':'Generated response.'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream);pr,pu=await start(provider)
            config={'poll_seconds':999,'backends':{'fixture':{'mode':'request','location':'hosted','url':pu+'/v1','model':'fixture','context':131072,'output':1024}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app);svc=app['service'];svc['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':svc['config']})
            def snapshot():
                with contextlib.closing(store.connect(root/'state')) as db:return execution_status.snapshot(db,'job')
            async def completed(ident):
                for _ in range(400):
                    status=snapshot()
                    if any(r['id']==ident and r['state']=='complete' for r in status['requests']):return status
                    await asyncio.sleep(.025)
                self.fail('scripted native request did not finish')
            try:
                initial=service.create(svc,{'id':'job','lifetime':'job','completion':'explicit','backend':'fixture','station':{'directory':str(work),'tools':[]}})
                service.submit_input(svc,'job',{'id':'one','text':'Generated first turn.'})
                first=await completed('one');self.assertEqual(first['phase'],'idle');self.assertNotEqual(first['instance']['state'],'complete')
                await service.control(svc,'job','wait','wait-one');self.assertEqual(snapshot()['phase'],'waiting')
                await service.control(svc,'job','pause');self.assertEqual(snapshot()['phase'],'paused')
                await service.control(svc,'job','resume');self.assertEqual(snapshot()['phase'],'waiting')
                service.submit_input(svc,'job',{'id':'two','text':'Generated event wake.'})
                self.assertFalse(snapshot()['instance'].get('awaiting_event',False))
                second=await completed('two');self.assertEqual(second['phase'],'idle');self.assertEqual(len(calls),2)
                # Queue a request under a hold so finishing must cancel it rather than run/fake-complete it.
                await service.control(svc,'job','pause')
                service.submit_input(svc,'job',{'id':'never','text':'Generated never-run work.'})
                async with ClientSession(headers={'Authorization':'Bearer '+svc['token']}) as http:
                    async with http.post(url+'/instances/job/complete',json={'id':'done','result':'Generated explicit result.'}) as response:
                        self.assertEqual(response.status,200);self.assertEqual((await response.json())['state'],'complete')
                final=snapshot();self.assertEqual(final['phase'],'complete');self.assertEqual(final['instance']['session'],initial['session'])
                self.assertEqual(final['instance']['result'],'Generated explicit result.')
                self.assertEqual(next(r for r in final['requests'] if r['id']=='never')['state'],'cancelled')
                await service.control(svc,'job','complete','done',result='Generated explicit result.')
                with self.assertRaises(ValueError):await service.control(svc,'job','complete','done',result='Changed result')
                with self.assertRaises(ValueError):service.submit_input(svc,'job',{'text':'Must refuse resurrection'})
                with contextlib.closing(store.connect(root/'state')) as db:
                    self.assertEqual(sum(e['kind']=='instance.complete' for e in store.events(db,'job')),1)
                self.assertEqual(len(calls),2)
            finally:
                await service.control(svc,'job','delete');await runner.cleanup();await pr.cleanup()

    async def test_wait_is_only_projected_after_pending_work_and_admission_clears_it(self):
        with tempfile.TemporaryDirectory() as temp:
            svc=service.application(Path(temp)/'state',{'backends':{'local':{'mode':'request','location':'local','model':'fixture','url':'http://127.0.0.1:1'}}},'http://fixture')['service']
            with patch.object(service,'ensure_worker'):
                service.create(svc,{'id':'job','lifetime':'job','completion':'explicit','backend':'local','station':{'directory':temp,'tools':[]}})
                service.submit_input(svc,'job',{'id':'pending','text':'Generated work'})
                await service.control(svc,'job','wait','waiting')
                with contextlib.closing(store.connect(svc['root'])) as db:self.assertEqual(execution_status.snapshot(db,'job')['phase'],'queued')
                with store.transaction(svc['root']) as db:
                    request=store.require(db,'requests','pending');request['state']='complete';store.put(db,'requests','pending',request)
                with contextlib.closing(store.connect(svc['root'])) as db:self.assertEqual(execution_status.snapshot(db,'job')['phase'],'waiting')
                service.submit_input(svc,'job',{'id':'new','text':'Generated event'})
                with contextlib.closing(store.connect(svc['root'])) as db:self.assertEqual(execution_status.snapshot(db,'job')['phase'],'queued')
