"""Generated private turns leave neither diagnostics nor completed canonical copies."""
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

class NativePrivacy(unittest.IsolatedAsyncioTestCase):
    async def test_completed_turn_rotates_and_can_handle_a_second_input(self):
        if not (Path.home()/'.opencode/bin/opencode').is_file():self.skipTest('native unavailable')
        with tempfile.TemporaryDirectory(prefix='generated-private-') as temp:
            root=Path(temp);work=root/'work';work.mkdir();calls=[]
            async def upstream(request):
                calls.append(await request.json())
                return web.Response(body=chunk({'role':'assistant','content':'GENERATED_PRIVATE_REPLY'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream);pr,pu=await start(provider)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'local','url':pu+'/v1','model':'fixture'}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app);svc=app['service'];svc['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':svc['config']})
            try:
                instance=service.create(svc,{'id':'private','backend':'fixture','privacy':{'diagnostics':False,'completed_turns':'discard'},'station':{'directory':str(work),'tools':[]}})
                prior=instance['session']
                for n in range(2):
                    service.submit_input(svc,'private',{'id':'r'+str(n),'text':'GENERATED_PRIVATE_INPUT_'+str(n)})
                    for _ in range(500):
                        with contextlib.closing(store.connect(root/'state')) as db:
                            observed=execution_status.snapshot(db,'private');rotated=store.events(db,'private',kind='session.rotated')
                        if len(rotated)>n:break
                        await asyncio.sleep(.025)
                    self.assertGreater(len(rotated),n,str(observed))
                    self.assertNotEqual(prior,observed['instance']['session']);prior=observed['instance']['session']
                folder=root/'state/instances/private'
                self.assertFalse((folder/'server.log').exists());self.assertFalse((folder/'worker.log').exists());self.assertFalse((folder/'transcript.json').exists())
                with contextlib.closing(store.connect(root/'state')) as db:
                    self.assertTrue(all('text' not in r for r in store.all_records(db,'requests')))
                    self.assertFalse(any(e['kind'] in ('chunk','output') for e in store.events(db)))
                database=folder/'data/opencode/opencode.db'
                self.assertTrue(database.exists())
                for path in (database,database.with_name(database.name+'-wal')):
                    if path.exists():self.assertNotIn(b'GENERATED_PRIVATE_',path.read_bytes())
                self.assertEqual(len(calls),2)
            finally:
                await service.control(svc,'private','delete');await runner.cleanup();await pr.cleanup()
