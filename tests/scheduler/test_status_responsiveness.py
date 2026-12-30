"""Public status stays readable while a worker/native peer is blocked; no inference."""
import asyncio
import os
import contextlib
import tempfile
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch, Mock
from aiohttp import ClientPayloadError
from cointos_scheduler import service, store, worker, model, lifecycle_push
from tests.scheduler import test_lifecycle as fixtures
from tests.scheduler import test_worker_recovery as worker_fixtures


class StatusResponsiveness(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.LifecyclePolicyTest.asyncSetUp
    call=fixtures.LifecyclePolicyTest.call

    async def test_live_transcript_follows_native_message_cursor_without_export(self):
        _, instance = await self.call('/instances', {'id': 'viewer', 'backend': 'hosted',
                                                     'station': {'directory': str(self.work), 'tools': []}})
        root = self.app['service']['root']
        directory = root / 'instances' / 'viewer'
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'password').write_text('generated')
        with store.transaction(root) as db:
            instance.update(server_url='http://generated-native', session='ses_test')
            store.put(db, 'instances', 'viewer', instance)
        history = [{'id': str(i), 'type': 'user', 'text': str(i)} for i in range(100)]
        running = {'id': 'live', 'type': 'assistant', 'content': [
            {'type': 'tool', 'name': 'shell', 'state': {'status': 'running', 'input': {'command': 'date'}}}]}
        pages = [{'data': history, 'cursor': {'next': 'more'}}, {'data': [running], 'cursor': {'next': 'end'}}]
        with patch.object(worker, 'native', side_effect=pages) as native:
            status, result = await self.call('/instances/viewer/transcript?live=1')
        self.assertEqual(status, 200)
        self.assertEqual(result['data']['messages'], history + [running])
        self.assertEqual([call.args[2] for call in native.call_args_list], [
            'session/ses_test/message?limit=100&order=asc', 'session/ses_test/message?limit=100&cursor=more'])

    async def test_worker_write_lock_does_not_freeze_health_or_durable_status(self):
        _,instance=await self.call('/instances',{'id':'blocked-writer','backend':'local','station':{'directory':str(self.work),'tools':[]}})
        acquired=threading.Event();release=threading.Event()
        def hold_writer():
            with store.transaction(self.app['service']['root']):
                acquired.set();release.wait(2)
        thread=threading.Thread(target=hold_writer);thread.start()
        await asyncio.to_thread(acquired.wait)
        try:
            # Exercise both unchanged maintenance and an actual configuration change.
            for changed in (False,True):
                if changed:self.app['service']['config']['backends']['local']['model']='changed-fixture'
                entered = threading.Event()
                # Changed configuration must reach the contended write;
                # unchanged configuration should only need the read path.
                module, name = (store, 'transaction') if changed else (service, '_prepare_backend_refresh')
                original = getattr(module, name)
                def observed(*args, **kwargs):
                    entered.set()
                    return original(*args, **kwargs)
                start=time.monotonic()
                with patch.object(module, name, observed):
                    refresh=asyncio.create_task(service.reconcile_backend(self.app['service'],instance))
                    self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                results=await asyncio.gather(self.call('/health'),self.call('/instances/blocked-writer/status'),self.call('/capabilities'))
                self.assertLess(time.monotonic()-start,.5)
                self.assertTrue(all(code==200 for code,_ in results))
                self.assertEqual(results[1][1]['phase'],'idle')
                if changed:
                    self.assertFalse(refresh.done())
                    release.set();await refresh
                else:await refresh
        finally:release.set();await asyncio.to_thread(thread.join)

    async def test_blocked_native_export_does_not_block_status(self):
        _,instance=await self.call('/instances',{'id':'blocked-native','backend':'local','station':{'directory':str(self.work),'tools':[]}})
        directory=self.app['service']['root']/'instances'/'blocked-native';directory.mkdir(parents=True)
        (directory/'password').write_text('generated')
        with store.transaction(self.app['service']['root']) as db:
            instance['server_url']='http://generated-native';store.put(db,'instances',instance['id'],instance)
        entered=threading.Event();release=threading.Event()
        def blocked(*args,**kwargs):entered.set();release.wait(2);return {'data':{'messages':[]}}
        with patch.object(worker,'native',side_effect=blocked):
            export=asyncio.create_task(self.call('/instances/blocked-native/transcript'))
            # Fail rather than hang if the export never reaches the blocked native call.
            while not entered.is_set() and not export.done():await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set(),'transcript export did not reach the native call')
            try:
                start=time.monotonic()
                health,status=await asyncio.gather(self.call('/health'),self.call('/instances/blocked-native/status'))
                self.assertLess(time.monotonic()-start,.5)
                self.assertEqual(health[0],200);self.assertEqual(status[1]['phase'],'idle')
            finally:release.set();await export

    async def test_chunk_persistence_waits_in_order_without_freezing_status(self):
        _,instance=await self.call('/instances',{'id':'streaming','backend':'hosted','station':{'directory':str(self.work),'tools':[]}})
        acquired=threading.Event();release=threading.Event();thread=None
        chunks=[b'data: {"choices":[{"delta":{"content":"one"}}]}\n\n',
                b'data: {"choices":[{"delta":{"content":"two"},"finish_reason":"stop"}]}\n\n',b'data: [DONE]\n\n']
        def hold_writer():
            with store.transaction(self.app['service']['root']):
                acquired.set();release.wait(2)
        async def forward(backend,body,emit):
            nonlocal thread
            thread=threading.Thread(target=hold_writer);thread.start()
            await asyncio.to_thread(acquired.wait)
            for chunk in chunks:await emit(chunk)
        headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],'streaming')}
        with patch.object(model,'forward',side_effect=forward):
            async with self.http.post(self.url+'/v1/chat/completions',json={'messages':[{'role':'user','content':'Generated frame-order fixture'}],'stream':True},headers=headers) as response:
                try:
                    start=time.monotonic()
                    health,status=await asyncio.gather(self.call('/health'),self.call('/instances/streaming/status'))
                    self.assertLess(time.monotonic()-start,.5)
                    self.assertEqual(health[0],200);self.assertEqual(status[0],200)
                finally:release.set()
                self.assertEqual(await response.read(),b''.join(chunks))
            if thread:await asyncio.to_thread(thread.join)
        with store.connect(self.app['service']['root']) as db:
            records=store.all_records(db,'metrics')
            for _ in range(50):
                if records:break
                await asyncio.sleep(.01)
                records=store.all_records(db,'metrics')
            self.assertEqual(len(records),1);self.assertEqual(records[0]['state'],'complete')
            receipts=[row['data']['chunk'] for row in store.events(db) if row['kind']=='chunk']
            self.assertEqual(receipts,[chunk.decode() for chunk in chunks])

    async def test_read_connections_do_not_self_wake_but_commits_do(self):
        watcher=lifecycle_push.LifecycleWatcher(self.app['service']['root']).start()
        dirty=watcher.subscribe()
        try:
            for _ in range(5):
                with contextlib.closing(store.connect(self.app['service']['root'])) as db:
                    store.all_records(db,'requests')
                await asyncio.sleep(.01)
            self.assertFalse(dirty.is_set())
            with store.transaction(self.app['service']['root']) as db:
                store.emit(db,'generated','request.accepted',{'id':'generated'})
            await asyncio.wait_for(dirty.wait(),1)
        finally:watcher.close()

    async def test_hundreds_of_frames_batch_durably_and_replay_exactly(self):
        _,instance=await self.call('/instances',{'id':'batched','backend':'hosted','station':{'directory':str(self.work),'tools':[]}})
        chunks=[('data: {"choices":[{"delta":{"content":"'+str(i)+'"}}]}\n\n').encode() for i in range(200)]
        chunks+=[b'data: [DONE]\n\n']
        async def forward(backend,body,emit):
            for chunk in chunks:await emit(chunk)
        headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],'batched')}
        body={'messages':[{'role':'user','content':'Generated ordered-batch fixture'}],'stream':True}
        original=service._persist_chunks
        with patch.object(model,'forward',side_effect=forward) as upstream,patch.object(service,'_persist_chunks',wraps=original) as commits:
            start=time.monotonic()
            async with self.http.post(self.url+'/v1/chat/completions',json=body,headers=headers) as response:
                first=await response.content.readline()
                self.assertLess(time.monotonic()-start,.5)
                self.assertEqual(first+await response.read(),b''.join(chunks))
            async with self.http.post(self.url+'/v1/chat/completions',json=body,headers=headers) as replay:
                self.assertEqual(await replay.read(),b''.join(chunks))
            self.assertEqual(upstream.call_count,1)
            self.assertLessEqual(commits.call_count,20)
        with contextlib.closing(store.connect(self.app['service']['root'])) as db:
            self.assertEqual([row['data']['chunk'].encode() for row in store.events(db) if row['kind']=='chunk'],chunks)
            self.assertEqual(store.all_records(db,'inference')[0]['state'],'complete')

    async def test_cancelled_inflight_batch_is_committed_once_and_finally_drained(self):
        receipts=service._ChunkReceipts(self.app['service']['root'],'cancelled-batch')
        entered=threading.Event();release=threading.Event();original=service._persist_chunks
        def blocked(*args):entered.set();release.wait(2);return original(*args)
        with patch.object(service,'_persist_chunks',side_effect=blocked):
            await receipts.add(1,b'first\n')
            flush=asyncio.create_task(receipts.flush())
            await asyncio.to_thread(entered.wait)
            flush.cancel();release.set()
            with self.assertRaises(asyncio.CancelledError):await flush
            await receipts.add(1,b'last\n')
            await receipts.close()
        with contextlib.closing(store.connect(self.app['service']['root'])) as db:
            self.assertEqual([row['data']['chunk'] for row in store.events(db) if row['kind']=='chunk'],['first\n','last\n'])

    async def test_background_storage_failure_retries_and_finally_drains(self):
        receipts=service._ChunkReceipts(self.app['service']['root'],'retry-batch')
        original=service._persist_chunks;calls=[]
        def transient(*args):
            calls.append(True)
            if len(calls)==1:raise RuntimeError('generated transient SQLite failure')
            return original(*args)
        with patch.object(service,'_persist_chunks',side_effect=transient):
            await receipts.add(1,b'kept\n');receipts.wake.set()
            for _ in range(100):
                if len(calls)>=2:break
                await asyncio.sleep(.005)
            await receipts.close()
        self.assertGreaterEqual(len(calls),2)
        with contextlib.closing(store.connect(self.app['service']['root'])) as db:
            self.assertEqual([row['data']['chunk'] for row in store.events(db) if row['kind']=='chunk'],['kept\n'])

    async def test_batch_threshold_does_not_wait_for_blocked_commit_below_cap(self):
        receipts=service._ChunkReceipts(self.app['service']['root'],'wire-hotpath')
        entered=threading.Event();release=threading.Event();original=service._persist_chunks
        def blocked(*args):entered.set();release.wait(2);return original(*args)
        with patch.object(service,'_persist_chunks',side_effect=blocked):
            await receipts.add(1,b'first');receipts.wake.set()
            await asyncio.to_thread(entered.wait)
            try:
                await asyncio.wait_for(receipts.add(1,b'x'*8192),.1)
            finally:release.set();await receipts.close()

    async def test_terminal_state_stays_latched_across_blank_sse_lines(self):
        self.app['service']['config']['backends']['local']['upstream_scheduler']=True
        _,instance=await self.call('/instances',{'id':'terminal-lines','backend':'local','station':{'directory':str(self.work),'tools':[]}})
        chunks=[b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',b'\n',b'data: [DONE]\n',b'\n']
        async def forward(backend,body,emit):
            for data in chunks:await emit(data)
        headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],instance['id'])}
        with patch.object(model,'forward',side_effect=forward),patch.object(service.injection,'pending',return_value=['generated-new-event']) as pending:
            async with self.http.post(self.url+'/v1/chat/completions',json={'messages':[{'role':'user','content':'Generated terminal test'}],'stream':True},headers=headers) as response:
                self.assertEqual(await response.read(),b''.join(chunks))
            pending.assert_not_called()

    async def test_diagnostic_and_metric_failures_still_release_inflight_waiters(self):
        _,instance=await self.call('/instances',{'id':'cleanup-failure','backend':'hosted','station':{'directory':str(self.work),'tools':[]}})
        entered=asyncio.Event();release=asyncio.Event();done=[]
        async def forward(backend,body,emit):
            entered.set();await release.wait();await emit(b'data: [DONE]\n\n')
        headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],instance['id'])}
        original=service._ChunkReceipts.close
        async def broken_close(receipts):await original(receipts);raise RuntimeError('generated diagnostic close failure')
        with patch.object(model,'forward',side_effect=forward),patch.object(service._ChunkReceipts,'close',broken_close),patch.object(service,'_persist_metrics',side_effect=RuntimeError('generated metrics failure')):
            request=asyncio.create_task(self.http.post(self.url+'/v1/chat/completions',json={'messages':[{'role':'user','content':'Generated cleanup test'}],'stream':True},headers=headers))
            await entered.wait();done=list(self.app['service']['inflight'].values());release.set()
            response=await request;await response.read();response.close()
            for _ in range(100):
                if all(event.is_set() for event in done):break
                await asyncio.sleep(.005)
        self.assertTrue(done);self.assertTrue(all(event.is_set() for event in done))
        self.assertFalse(self.app['service']['inflight']);self.assertFalse(self.app['service']['inference_tasks'])

    async def test_permanent_diagnostic_failure_never_records_false_complete(self):
        _,instance=await self.call('/instances',{'id':'lost-diagnostics','backend':'hosted','station':{'directory':str(self.work),'tools':[]}})
        async def forward(backend,body,emit):await emit(b'data: [DONE]\n\n')
        headers={'Authorization':'Bearer '+service.instance_token(self.app['service'],instance['id'])}
        with patch.object(model,'forward',side_effect=forward),patch.object(service,'_persist_chunks',side_effect=RuntimeError('generated permanent storage failure')):
            async with self.http.post(self.url+'/v1/chat/completions',json={'messages':[{'role':'user','content':'Generated durable-receipt test'}],'stream':True},headers=headers) as response:
                with contextlib.suppress(ClientPayloadError):await response.read()
            for _ in range(100):
                if not self.app['service']['inflight']:break
                await asyncio.sleep(.005)
        self.assertFalse(self.app['service']['inflight'])
        with contextlib.closing(store.connect(self.app['service']['root'])) as db:
            self.assertEqual(store.all_records(db,'inference')[0]['state'],'uncertain')


class IdleWorkerWrites(unittest.TestCase):
    def test_idle_worker_waits_without_taking_write_transactions(self):
        with tempfile.TemporaryDirectory(prefix='generated-idle-worker-') as temp:
            root,inst=worker_fixtures._setup_instance(Path(temp)/'runtime','idle-only')
            waits=[];transactions=[];original=store.transaction
            @contextlib.contextmanager
            def transaction(path):
                transactions.append(True)
                with original(path) as db:yield db
            process=Mock();process.pid=42424;process.poll.side_effect=lambda:0 if len(waits)>=3 else None
            with patch.dict(os.environ,{'COINTOS_SCHEDULER_INSTANCE_TOKEN':'generated'}),patch.object(worker,'launch',return_value=(process,'http://generated-native',{'poll_seconds':999})),patch.object(worker,'_setup_native_session'),patch.object(worker,'observe'),patch.object(worker,'_wait_for_commit',side_effect=lambda *args:(waits.append(args) or args[2])),patch.object(store,'transaction',side_effect=transaction):
                worker.work(root,'idle-only')
            self.assertEqual(len(waits),3)
            self.assertEqual(len(transactions),2)  # startup ownership + daemon readiness only
