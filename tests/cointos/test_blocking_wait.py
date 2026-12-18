import asyncio
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch
from cointos import service, storage, mcp


class PersistentWait(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_agents_can_use_the_same_wait_primitive(self):
        with tempfile.TemporaryDirectory() as directory:
            state={'root':storage.initialize(directory),'config':{}}
            station={'id':'desk','directory':directory,'tools':[]}
            with storage.transaction(state['root']) as db:
                storage.put(db,'stations','desk',station)
                storage.put(db,'identities','parent',{'id':'parent','instance':'execution',
                    'state':'active','station':'desk','definition':{'agent_tools':['wait_for_events']},'publish':['*']})
            actor={'identity':'parent','execution':'execution','ephemeral':False}
            for phase in ('running','waiting'):
                observed={'instance':{'id':'execution','station':station},'revision':1,'phase':phase,
                          'requests':[{'id':'current','state':'running'}]}
                with patch.object(service,'runtime',new=AsyncMock(return_value=observed)), patch.object(
                        service,'wait_for_admission',new=AsyncMock(return_value=None)) as wait:
                    self.assertIsNone(await service.tool(state,actor,'wait_for_events',{}))
                    wait.assert_awaited_once_with(state,actor,{},observed)


class BlockingWait(unittest.IsolatedAsyncioTestCase):
    async def test_wait_only_finishes_after_native_admission_and_replays_without_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            storage.initialize(root)
            app={'root':root,'config':{'scheduler_url':'http://fixture'},'runtime_token':'secret'}
            actor={'execution':'fixture'}
            old={'revision':4,'requests':[{'id':'old','state':'running'}]}
            status={'phase':'waiting','requests':old['requests']}
            changed=asyncio.Queue()
            async def events(*args,**kwargs):
                self.assertEqual((kwargs['after'],kwargs['owner']),(4,'fixture'))
                while True:yield await changed.get()
            async def snapshot(*args):return status
            with patch.object(service.execution_state,'control',new=AsyncMock()) as control, patch.object(service.execution_state,'snapshot',new=snapshot), patch.object(service.runtime_feed,'iter_lifecycle_events',new=events):
                task=asyncio.create_task(service.wait_for_admission(app,actor,{'id':'call'},old))
                await asyncio.sleep(.01)
                self.assertFalse(task.done())
                status['requests']=[*old['requests'],{'id':'new','state':'queued'}]
                await changed.put({});await asyncio.sleep(.01)
                self.assertFalse(task.done())
                status['requests'][-1].update(state='running',admitted_at=1)
                await changed.put({})
                self.assertIsNone(await asyncio.wait_for(task,1))
                self.assertEqual(control.call_args.kwargs,{'after_requests':['old']})
                self.assertIsNone(await service.wait_for_admission(app,actor,{'id':'call'},old))
                self.assertEqual(control.await_count,1)

    async def test_terminal_control_cancels_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);storage.initialize(root)
            app={'root':root,'config':{},'runtime_token':'secret'}
            with patch.object(service.execution_state,'control',new=AsyncMock()),patch.object(service.execution_state,'snapshot',new=AsyncMock(return_value={'phase':'stopped','requests':[]})):
                with self.assertRaisesRegex(ValueError,'ended while waiting'):
                    await service.wait_for_admission(app,{'execution':'fixture'},{'id':'call'},{'revision':0,'requests':[]})


class WaitTransport(unittest.TestCase):
    def test_unlimited_http_wait_empty_content_and_unique_call_id(self):
        with patch.dict('os.environ',{'COINTOS_URL':'http://fixture','COINTOS_TOKEN':'secret'}),patch.object(mcp,'call',return_value=None) as call:
            self.assertEqual(mcp.respond({'method':'tools/call','params':{'name':'wait_for_events','arguments':{}}}),{'content':[]})
            self.assertIsNone(call.call_args.kwargs['timeout'])
            self.assertTrue(call.call_args.args[3]['id'])

class WaitParentMessage(unittest.IsolatedAsyncioTestCase):
    async def test_message_goes_once_to_immediate_parent_after_wait_is_armed(self):
        for parent_job in (None,'direct-parent'):
            with tempfile.TemporaryDirectory() as directory:
                state={'root':storage.initialize(directory),'config':{}}
                actor={'execution':'child','ephemeral':True}
                with storage.transaction(state['root']) as db:
                    storage.put(db,'streams','agent.messages',{'id':'agent.messages'})
                    storage.put(db,'ephemera','child',{'id':'child','parent':'root',
                        **({'parent_job':parent_job} if parent_job else {})})
                body={'id':'same-call','parent_message':'Waiting for the build result.'}
                observed={'revision':4,'requests':[]}
                async def arm(*args,**kwargs):
                    with storage.connect(state['root']) as db:
                        self.assertEqual(len(storage.events(db,'agent.messages')),0)
                with patch.object(service.execution_state,'control',new=AsyncMock(side_effect=arm)), patch.object(
                    service.execution_state,'snapshot',new=AsyncMock(return_value={
                        'phase':'running','requests':[{'id':'new','state':'running','admitted_at':1}]})):
                    await service.wait_for_admission(state,actor,body,observed)
                    await service.wait_for_admission(state,actor,body,observed)
                with storage.connect(state['root']) as db:
                    events=storage.events(db,'agent.messages')
                self.assertEqual(len(events),1)
                self.assertEqual(events[0]['payload']['to'],parent_job or 'root')
                self.assertEqual(events[0]['publisher'],'child')
                self.assertEqual(events[0]['payload']['text'],body['parent_message'])
                with self.assertRaisesRegex(ValueError,'different parent_message'):
                    await service.wait_for_admission(state,actor,{**body,'parent_message':'changed'},observed)

class WaitShutdown(unittest.IsolatedAsyncioTestCase):
    async def test_http_shutdown_releases_reader_without_erasing_durable_wait(self):
        import time
        from aiohttp import web,ClientSession,ServerDisconnectedError
        with tempfile.TemporaryDirectory() as directory:
            token=Path(directory)/'runtime-token';token.write_text('generated')
            app=service.application(Path(directory)/'state',{'scheduler_token_file':str(token)},'http://generated')
            app.on_startup.clear();app.on_cleanup.clear()
            state=app['service'];entered=asyncio.Event()
            with storage.transaction(state['root']) as db:
                storage.put(db,'tool_waits','retained',{'id':'retained','admitted':['old']})
            async def waiting(*args):entered.set();await asyncio.Event().wait()
            async def handler(request):
                return web.json_response(await service.suspended_tool(request,state,{},'wait_for_events',{}))
            app.router.add_get('/generated-wait',handler)
            runner=web.AppRunner(app,shutdown_timeout=1);await runner.setup()
            site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
            port=site._server.sockets[0].getsockname()[1]
            patched=patch.object(service,'tool',side_effect=waiting);patched.start();self.addCleanup(patched.stop)
            async with ClientSession() as client:
                request=asyncio.create_task(client.get('http://127.0.0.1:'+str(port)+'/generated-wait'))
                await asyncio.wait_for(entered.wait(),1)
                started=time.monotonic();await runner.cleanup()
                self.assertLess(time.monotonic()-started,.5)
                with self.assertRaises((ServerDisconnectedError,OSError)):
                    await request
            self.assertEqual(state['suspended_tools'],set())
            with storage.connect(state['root']) as db:
                self.assertEqual(storage.get(db,'tool_waits','retained'),{'id':'retained','admitted':['old']})

    async def test_client_disconnect_releases_suspended_tool_without_polling(self):
        import time
        from aiohttp import web
        with tempfile.TemporaryDirectory() as directory:
            token=Path(directory)/'runtime-token';token.write_text('generated')
            app=service.application(Path(directory)/'state',{'scheduler_token_file':str(token)},'http://generated')
            app.on_startup.clear();app.on_cleanup.clear()
            state=app['service'];entered=asyncio.Event();cancelled=asyncio.Event()
            async def waiting(*args):
                entered.set()
                try: await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set();raise
            async def handler(request):
                await request.json()
                return web.json_response(await service.suspended_tool(request,state,{},'wait_for_events',{}))
            app.router.add_post('/generated-wait',handler)
            runner=web.AppRunner(app,shutdown_timeout=1);await runner.setup()
            site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
            port=site._server.sockets[0].getsockname()[1]
            patched=patch.object(service,'tool',side_effect=waiting);patched.start();self.addCleanup(patched.stop)
            reader,writer=await asyncio.open_connection('127.0.0.1',port)
            try:
                writer.write(b'POST /generated-wait HTTP/1.1\r\nHost: 127.0.0.1\r\n'
                             b'Content-Type: application/json\r\nContent-Length: 2\r\n'
                             b'Connection: close\r\n\r\n{}')
                await writer.drain()
                await asyncio.wait_for(entered.wait(),1)
                started=time.monotonic();writer.close();await writer.wait_closed()
                await asyncio.wait_for(cancelled.wait(),.25)
                self.assertLess(time.monotonic()-started,.25)
                for _ in range(100):
                    if not state['suspended_tools']:
                        break
                    await asyncio.sleep(.005)
                self.assertEqual(state['suspended_tools'],set())
            finally:
                if not writer.is_closing():
                    writer.close()
                    await writer.wait_closed()
                await runner.cleanup()

    async def test_wait_for_admission_does_not_park_over_unconsumed_native_inbox_injection(self):
        from unittest.mock import AsyncMock, patch
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            svc = {'root': root, 'config': {'scheduler_url': 'http://127.0.0.1:4212'}, 'runtime_token': 'tok'}
            actor = {'identity': 'alice', 'execution': 'job1', 'ephemeral': True}
            observed_enqueued = {
                'phase': 'running',
                'revision': 10,
                'requests': [
                    {'id': 'turn1', 'state': 'running', 'admitted_at': 1.0},
                    {'id': 'inj1', 'state': 'running', 'admitted_at': 2.0, 'native_inbox': 'enqueued'},
                ],
            }
            controls = []
            async def fake_control(_svc, _exec, action, _op, _rt, after_requests=None):
                controls.append((action, after_requests))
            with patch.object(service.execution_state, 'control', side_effect=fake_control), \
                 patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value=observed_enqueued)):
                out = await service.wait_for_admission(svc, actor, {'id': 'w-enq'}, observed_enqueued)
            self.assertIsNone(out)
            # Only turn1 was already consumed; inj1 (native_inbox='enqueued') was NOT in after_requests,
            # so wait_for_admission returned immediately without parking.
            self.assertEqual(controls, [('wait', ['turn1'])])
            with storage.connect(root) as db:
                rec = storage.get(db, 'tool_waits', 'wait:job1:w-enq')
                self.assertTrue(rec['complete'])
                self.assertEqual(rec['admitted'], ['turn1'])

            # Once inj1 is delivered to the model (native_inbox='delivered'), wait_for_admission
            # includes both turn1 and inj1 in after_requests and parks until a later event arrives.
            observed_delivered = {
                'phase': 'running',
                'revision': 12,
                'requests': [
                    {'id': 'turn1', 'state': 'running', 'admitted_at': 1.0},
                    {'id': 'inj1', 'state': 'running', 'admitted_at': 2.0, 'native_inbox': 'delivered'},
                ],
            }
            observed_next = {
                'phase': 'running',
                'revision': 13,
                'requests': [
                    *observed_delivered['requests'],
                    {'id': 'ev2', 'state': 'running', 'admitted_at': 3.0},
                ],
            }
            snapshots = [observed_delivered, observed_next]
            async def fake_iter(*_args, **_kwargs):
                yield {'seq': 13, 'kind': 'request.running'}
            controls.clear()
            with patch.object(service.execution_state, 'control', side_effect=fake_control), \
                 patch.object(service.execution_state, 'snapshot', new=AsyncMock(side_effect=snapshots)), \
                 patch.object(service.runtime_feed, 'iter_lifecycle_events', side_effect=fake_iter):
                out2 = await service.wait_for_admission(svc, actor, {'id': 'w-del'}, observed_delivered)
            self.assertIsNone(out2)
            self.assertEqual(controls, [('wait', ['turn1', 'inj1'])])
