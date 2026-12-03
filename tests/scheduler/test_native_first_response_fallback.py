"""A real stock native worker continues the original job after first-response refusal."""
import asyncio
import contextlib
from pathlib import Path
import tempfile

from aiohttp import web
import pytest
from cointos_scheduler import service, store
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk

pytestmark=pytest.mark.slow


@pytest.mark.skipif(not (Path.home()/'.opencode/bin/opencode').is_file(),reason='native unavailable')
def test_native_first_error_tries_fallback_and_completes_original_input():
    async def run():
        with tempfile.TemporaryDirectory(prefix='native-first-fallback-') as temporary:
            root=Path(temporary);work=root/'work';work.mkdir()
            calls=[]
            async def provider(request):
                body=await request.json();calls.append(body['model'])
                if body['model']=='broken':return web.json_response({'error':{'message':'authentication refused: invalid_grant'}},status=400)
                return web.Response(body=chunk({'role':'assistant','content':'Original task completed on fallback.'})+
                    chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            upstream=web.Application();upstream.router.add_post('/v1/chat/completions',provider)
            provider_runner,provider_url=await start(upstream)
            backends={name:{'mode':'opencode','location':'hosted','provider':provider_name,'model':name,
                'provider_config':{'package':'@opencode/ai/providers/openai-compatible',
                    'settings':{'baseURL':provider_url+'/v1','apiKey':'generated-only'},
                    'models':{name:{'limit':{'context':32768,'output':1024}}}}}
                for name,provider_name in [('broken','fixture-broken'),('working','fixture-working')]}
            app=service.application(root/'state',{'poll_seconds':.01,'backends':backends},'http://generated')
            runner,url=await start(app);svc=app['service'];svc['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':svc['config']})
            try:
                original=service.create(svc,{'id':'child','lifetime':'job','backend':'broken','backend_fallbacks':['working'],
                    'station':{'directory':str(work),'tools':[]}})
                service.submit_input(svc,'child',{'id':'original','text':'Complete the original task.',
                    'context':{'version':1,'instructions':'Generated fallback fixture.','history':[],'wake':''}})
                deadline=asyncio.get_running_loop().time()+20
                while asyncio.get_running_loop().time()<deadline:
                    with contextlib.closing(store.connect(root/'state')) as db:
                        current=store.require(db,'instances','child');request=store.require(db,'requests','original')
                    if request['state']=='complete':break
                    await asyncio.sleep(.02)
                assert request['state']=='complete', (current.get('state'),current.get('backend'),calls,request.get('last_error'))
                assert current['backend']=='working' and current['id']==original['id']
                assert request['text']=='Complete the original task.'
                assert set(calls)=={'broken','working'}
                assert current['session']==original['session']
                assert current['backend_fallbacks']==[]
                with store.connect(root/'state') as db:assert len(store.instance_requests(db,'child'))==1
            finally:
                await service.control(svc,'child','delete');await runner.cleanup();await provider_runner.cleanup()
    asyncio.run(run())
