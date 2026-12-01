"""Generated native cwd relocation preserves history and independent filesystem grants."""
import pytest
import asyncio
import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from aiohttp import web
from cointos_scheduler import service, store, worker
from tests.scheduler.test_runtime import start
from tests.scheduler.test_injection_boundaries import chunk


@pytest.mark.slow
class NativeStation(unittest.IsolatedAsyncioTestCase):
    async def test_retained_session_moves_outside_grants_without_moving_history(self):
        with tempfile.TemporaryDirectory(prefix='generated-native-station-') as temp:
            root=Path(temp);allowed=root/'allowed';allowed.mkdir();home=root/'home';home.mkdir()
            subprocess.run(['git', 'init', '-q', str(allowed)], check=True, env={'PATH':'/usr/bin:/bin','HOME':str(root),'GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_SYSTEM':'/dev/null'})
            (allowed/'visible').write_text('GENERATED_GRANTED_DATA')
            (home/'forbidden').write_text('GENERATED_DENIED_DATA')
            calls=[]
            async def provider(request):
                body=await request.json();calls.append(body)
                if len(calls) in (1,3):
                    command=f'printf CWD=; pwd; cat {allowed}/visible; cat {home}/forbidden'
                    delta={'role':'assistant','tool_calls':[{'index':0,'id':'call_generated','type':'function','function':{'name':'shell','arguments':json.dumps({'command':command,'description':'Generated grant verification'})}}]}
                    return web.Response(body=chunk(delta)+chunk(finish='tool_calls')+b'data: [DONE]\n\n',content_type='text/event-stream')
                return web.Response(body=chunk({'role':'assistant','content':'Generated completed turn.'})+chunk(finish='stop')+b'data: [DONE]\n\n',content_type='text/event-stream')
            upstream=web.Application();upstream.router.add_post('/v1/chat/completions',provider);pr,pu=await start(upstream)
            config={'poll_seconds':.02,'backends':{'fixture':{'mode':'request','location':'hosted','url':pu+'/v1','model':'fixture'}}}
            app=service.application(root/'state',config,'http://generated');runner,url=await start(app);svc=app['service'];svc['url']=url
            store.atomic_json(root/'state/controller.json',{'url':url,'config':svc['config']})
            async def complete(request_id):
                for _ in range(400):
                    with contextlib.closing(store.connect(svc['root'])) as db:
                        record=store.require(db,'requests',request_id)
                    if record['state']=='complete':return
                    await asyncio.sleep(.025)
                self.fail('generated native turn did not complete')
            try:
                inst=service.create(svc,{'id':'station','backend':'fixture','station':{'directory':str(allowed),'filesystem_roots':[str(allowed)],'tools':['shell']}})
                service.submit_input(svc,'station',{'id':'before','text':'Generated shell task.'});await complete('before')
                self.assertGreaterEqual(len(calls),2)
                tools=[m for m in calls[1]['messages'] if m.get('role')=='tool']
                self.assertTrue(tools)
                self.assertIn('GENERATED_GRANTED_DATA',json.dumps(tools));self.assertNotIn('GENERATED_DENIED_DATA',json.dumps(tools))
                await service.control(svc,'station','stop')
                database=svc['root']/'instances/station/data/opencode/opencode.db'
                with sqlite3.connect(database) as db:
                    before={table:db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall() for table in ('session_message','session_part')}
                self.assertTrue(before['session_message'])
                self.assertIn('GENERATED_GRANTED_DATA', str(before))
                moved=service.rebind(svc,'station',{'id':'move','backend':'fixture','station':{'directory':str(home),'filesystem_roots':[str(allowed)],'tools':['shell']}})
                self.assertEqual(moved['session'],inst['session'])
                await service.control(svc,'station','resume')
                for _ in range(200):
                    with contextlib.closing(store.connect(svc['root'])) as db:current=store.require(db,'instances','station')
                    if current.get('server_url')!=inst.get('server_url') and current.get('server_url'):
                        try:
                            info=await asyncio.to_thread(worker.native,current['server_url'],(svc['root']/'instances/station/password').read_text(),'session/'+inst['session'])
                            if info['data']['location']['directory']==str(home):break
                        except Exception:pass
                    await asyncio.sleep(.025)
                else:self.fail('retained native session did not relocate')
                with sqlite3.connect(database) as db:
                    after={table:db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall() for table in before}
                self.assertEqual(after,before)
                service.submit_input(svc,'station',{'id':'after','text':'Generated followup.'});await complete('after')
                self.assertEqual(len(calls),4)
                self.assertIn('CWD='+str(home), json.dumps(calls[-1]['messages']))
                self.assertTrue(any(m.get('role')=='tool' for m in calls[-1]['messages']))
                self.assertNotIn('GENERATED_DENIED_DATA', json.dumps(calls[-1]['messages']))
            finally:
                await service.control(svc,'station','delete');await runner.cleanup();await pr.cleanup()
