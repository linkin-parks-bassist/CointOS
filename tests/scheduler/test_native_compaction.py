"""Generated provider rejection through the real native compaction lifecycle."""
import pytest
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from aiohttp import web
from cointos_scheduler import service,store,worker
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk

pytestmark = pytest.mark.slow

class NativeCompaction(unittest.IsolatedAsyncioTestCase):
    async def test_size_rejection_compacts_and_retains_selected_context(self):
        await self.run_rejection(compaction=True)

    async def test_native_batch_rejection_without_compaction_exhausts_once(self):
        await self.run_rejection(compaction=False)

    async def run_rejection(self, compaction):
        if not (Path.home()/'.opencode/bin/opencode').is_file():self.skipTest('native runner unavailable')
        with tempfile.TemporaryDirectory(prefix='generated-compaction-') as temporary:
            root=Path(temporary);work=root/'work';work.mkdir();calls=[]
            async def upstream(request):
                body=await request.json();calls.append(body)
                if not compaction:
                    return web.json_response({'error':{'message':'native control: qwen4_serve: native batch tokens or context'}},status=400)
                if len(calls)==1:
                    return web.json_response({'error':{'code':'context_length_exceeded','message':'Maximum context length exceeded'}},status=400)
                summary='## Objective\n- Generated summary: prior work retained.\n\n## Requirements\n- Generated persona and retained event.\n\n## Decisions\n- (none)\n\n## Work State\n### Completed\n- Generated prior task.\n### Active\n- Generated current task.\n### Blocked\n- (none)\n\n## Next Move\n1. Answer the generated current task.\n\n## Relevant Files\n- (none)\n\n## Important Context\n- Generated retained event.'
                text=summary if len(calls)==2 else 'Generated recovered answer.'
                return web.Response(body=chunk({'role':'assistant','content':text})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            provider=web.Application();provider.router.add_post('/v1/chat/completions',upstream)
            pr,pu=await start(provider)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'local','url':pu+'/v1','model':'fixture','context':131072,'output':1024}}}
            app=service.application(root/'state',config,'http://placeholder');runner,url=await start(app)
            app['service']['url']=url;store.atomic_json(root/'state/controller.json',{'url':url,'config':app['service']['config']})
            try:
                seed={'format':'openai-text.v1','messages':[{'role':'user','content':'Generated prior task.','at':1},{'role':'assistant','content':'Generated prior answer.','at':2}]}
                instance=service.create(app['service'],{'id':'fixture','backend':'fixture','history':seed,'compaction':compaction,'station':{'directory':str(work),'tools':[]}})
                for _ in range(300):
                    with contextlib.closing(store.connect(root/'state')) as db:instance=store.require(db,'instances','fixture')
                    if instance.get('history_imported'):break
                    await asyncio.sleep(.03)
                password=(root/'state/instances/fixture/password').read_text()
                service.submit_input(app['service'],'fixture',{'id':'generated','text':'Generated current task.',
                    'context':{'version':1,'instructions':'Generated persona.','history':[{'role':'user','content':'Generated retained event.'}]}})
                for _ in range(500):
                    with contextlib.closing(store.connect(root/'state')) as db:result=store.require(db,'requests','generated')
                    if result['state'] in ('complete','exhausted','interrupted'):break
                    await asyncio.sleep(.03)
                if not compaction:
                    self.assertEqual(result['state'],'exhausted')
                    self.assertEqual(len(calls),1)
                    with contextlib.closing(store.connect(root/'state')) as db:
                        self.assertEqual(store.require(db,'instances','fixture')['state'],'exhausted')
                        kinds=[event['kind'] for event in store.events(db,'fixture')]
                    self.assertNotIn('request.interrupted',kinds)
                    for kind in ('context.exhausted','instance.exhausted','request.exhausted'):
                        self.assertEqual(kinds.count(kind),1)
                    return
                self.assertEqual(result['state'],'complete',json.dumps(result)+' call count='+str(len(calls)))
                self.assertGreaterEqual(len(calls),3)
                self.assertIn('Generated retained event.',json.dumps(calls[1]['messages']))
                self.assertIn('Generated summary:',json.dumps(calls[-1]['messages']))
                self.assertIn('Generated persona.',json.dumps(calls[-1]['messages']))
                self.assertFalse(any('runtime_purpose' in call for call in calls))
            finally:
                await service.control(app['service'],'fixture','delete');await runner.cleanup();await pr.cleanup()
