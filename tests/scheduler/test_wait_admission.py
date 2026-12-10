"""Blocking waits wake only after native admission, without using inference."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from unittest.mock import Mock

from aiohttp import ClientSession
from cointos_scheduler import execution_status, service, store, worker
from tests.scheduler.test_runtime import start


class WaitAdmission(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.app=service.application(Path(self.temp.name)/'state',{'backends':{
            'fixture':{'mode':'request','location':'hosted','model':'fixture','url':'http://127.0.0.1:1/v1'}}},'http://fixture')
        self.svc=self.app['service']
        self.worker_patch=patch.object(service,'ensure_worker');self.worker_patch.start();self.addCleanup(self.worker_patch.stop)
        service.create(self.svc,{'id':'job','backend':'fixture','lifetime':'job','completion':'explicit',
                               'station':{'directory':self.temp.name,'tools':[]}})
        service.submit_input(self.svc,'job',{'id':'active','text':'Generated original job'})
        with store.transaction(self.svc['root']) as db:
            r=store.require(db,'requests','active');r['state']='running';store.put(db,'requests','active',r)

    def status(self):
        with contextlib.closing(store.connect(self.svc['root'])) as db:return execution_status.snapshot(db,'job')

    async def test_idle_native_admission_releases_wait_and_records_receipt(self):
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        service.submit_input(self.svc,'job',{'id':'wake','text':'Generated waking event'})
        worker.record_native_admission(self.svc['root'],'job','wake')
        result=self.status()
        self.assertFalse(result['instance'].get('awaiting_event'))
        self.assertFalse(result['instance'].get('blocking_wait'))
        self.assertTrue(next(r for r in result['requests'] if r['id']=='wake')['admitted_at'])

    async def test_prior_request_reconciliation_does_not_wake_itself(self):
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        worker.record_native_admission(self.svc['root'],'job','active')
        self.assertTrue(self.status()['instance']['awaiting_event'])

    async def test_quiet_resume_arms_wait_before_worker_start(self):
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        await service.control(self.svc,'job','stop','mechanical-stop')
        observed=[]
        def start_worker(controller,instance):
            observed.append(self.status()['instance'])
        with patch.object(service,'ensure_worker',side_effect=start_worker):
            await service.control(self.svc,'job','resume','quiet-resume',after_requests=['active'])
        self.assertTrue(observed)
        self.assertTrue(all(row.get('blocking_wait') for row in observed))
        self.assertEqual(self.status()['instance']['wait_after_requests'],['active'])
        service.submit_input(self.svc,'job',{'id':'wake','text':'Generated wake after maintenance'})
        worker.record_native_admission(self.svc['root'],'job','wake')
        self.assertFalse(self.status()['instance'].get('blocking_wait'))

    async def test_public_wait_endpoint_keeps_input_boundary(self):
        runner,url=await start(self.app)
        try:
            async with ClientSession() as client:
                async with client.post(url+'/instances/job/wait',
                        headers={'Authorization':'Bearer '+self.svc['token']},
                        json={'id':'public-wait','after_requests':['active']}) as reply:
                    self.assertEqual(reply.status,200,await reply.text())
            instance=self.status()['instance']
            self.assertTrue(instance['blocking_wait'])
            self.assertEqual(instance['wait_after_requests'],['active'])
        finally:
            await runner.cleanup()

    async def test_queue_before_wait_registration_is_injected_before_waking(self):
        service.submit_input(self.svc,'job',{'id':'event','text':'Generated event','mode':'queue'})
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        self.assertEqual(self.status()['phase'],'waiting')
        with patch.object(worker,'native',return_value={}) as native:
            self.assertEqual(worker.admit_and_inject(self.svc['root'],'job','http://fixture','generated','session',[]),1)
        self.assertEqual(native.call_args.args[-1]['text'],'Generated event')
        result=self.status();self.assertEqual(result['phase'],'running')
        self.assertFalse(result['instance'].get('awaiting_event'))
        self.assertTrue(next(r for r in result['requests'] if r['id']=='event')['admitted_at'])

    async def test_admission_racing_wait_does_not_leave_a_stale_wait_flag(self):
        service.submit_input(self.svc,'job',{'id':'event','text':'Generated event'})
        with store.transaction(self.svc['root']) as db:
            r=store.require(db,'requests','event');r.update(state='running',admitted_at=1);store.put(db,'requests','event',r)
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        self.assertFalse(self.status()['instance'].get('awaiting_event'))

    async def test_recovery_wait_can_be_woken_by_queued_input(self):
        service.submit_input(self.svc,'job',{'id':'event','text':'Generated recovery wake'})
        await service.control(self.svc,'job','wait','wait',after_requests=['active'])
        admitted=threading.Event()
        def recovering(*args):
            if not admitted.wait(2):
                raise RuntimeError('recovery cannot finish before native input admission')
        def native(*args,**kwargs):
            admitted.set()
            return {}
        active=[]
        with patch.object(worker,'recover',side_effect=recovering),patch.object(worker,'native',side_effect=native):
            worker.recover_with_input_admission(self.svc['root'],'job','http://fixture',
                'generated','session',active,Mock(poll=Mock(return_value=None)),.01)
        self.assertEqual(active,['event'])
        self.assertEqual(self.status()['phase'],'running')
        self.assertTrue(next(r for r in self.status()['requests'] if r['id']=='event')['admitted_at'])

    async def test_native_transport_retry_does_not_generate_while_waiting(self):
        runner,url=await start(self.app);self.svc['url']=url
        try:
            await service.control(self.svc,'job','wait','wait',after_requests=['active'])
            async with ClientSession() as http:
                task=asyncio.create_task(http.post(url+'/v1/chat/completions',headers={
                    'Authorization':'Bearer '+service.instance_token(self.svc,'job')},json={
                    'messages':[{'role':'user','content':'Generated pre-event retry'}],'stream':True}))
                await asyncio.sleep(.025);self.assertFalse(task.done())
                service.submit_input(self.svc,'job',{'id':'event','text':'Generated event','mode':'queue'})
                await asyncio.sleep(.025);self.assertFalse(task.done())
                with patch.object(worker,'native',return_value={}):
                    worker.admit_and_inject(self.svc['root'],'job','http://fixture','generated','session',[])
                response=await asyncio.wait_for(task,1)
                self.assertEqual(response.status,200)
                self.assertIn('[DONE]',await response.text())
                with contextlib.closing(store.connect(self.svc['root'])) as db:
                    self.assertEqual(store.all_records(db,'inference'),[])
        finally:await runner.cleanup()

    async def test_mid_turn_inject_enqueued_in_native_inbox_wakes_wait_until_delivered_then_parks_cleanly(self):
        from cointos_scheduler import client as sched_client, native_events
        service.submit_input(self.svc,'job',{'id':'mid_inj','text':'mid-turn grant','mode':'inject'})
        with patch.object(worker,'native',return_value={}):
            count=worker.admit_and_inject(self.svc['root'],'job','http://fixture','generated','session',[])
        self.assertEqual(count,1)
        meta=next(r for r in self.status()['requests'] if r['id']=='mid_inj')
        self.assertEqual(meta['state'],'running')
        self.assertEqual(meta['native_inbox'],'enqueued')
        # Calling wait while mid_inj is still unconsumed in native inbox (excluded from after_requests)
        # must NOT park the execution.
        await service.control(self.svc,'job','wait','w-before-drain',after_requests=['active'])
        self.assertEqual(self.status()['phase'],'running')
        # Once OpenCode emits session.inbox.delivered for mid_inj, native_inbox transitions to delivered.
        delivered_ev={
            'type':'session.inbox.delivered',
            'data':{'inboxID':sched_client.native_message_id('mid_inj'),'sessionID':'session'},
        }
        with store.transaction(self.svc['root']) as db:
            inst=store.require(db,'instances','job')
            self.assertTrue(native_events.inbox_delivered(db,inst,delivered_ev))
        meta_after=next(r for r in self.status()['requests'] if r['id']=='mid_inj')
        self.assertEqual(meta_after['native_inbox'],'delivered')
        # Now wait with both active and delivered mid_inj in after_requests parks cleanly (no spin).
        await service.control(self.svc,'job','wait','w-after-drain',after_requests=['active','mid_inj'])
        self.assertEqual(self.status()['phase'],'waiting')
        # Reverse race: if session.inbox.delivered arrives before admit_and_inject commits, delivered is preserved.
        service.submit_input(self.svc,'job',{'id':'fast_inj','text':'fast grant','mode':'inject'})
        with store.transaction(self.svc['root']) as db:
            inst=store.require(db,'instances','job')
            self.assertTrue(native_events.inbox_delivered(db,inst,{
                'type':'session.inbox.delivered',
                'data':{'inboxID':sched_client.native_message_id('fast_inj'),'sessionID':'session'},
            }))
        with patch.object(worker,'native',return_value={}):
            worker.admit_and_inject(self.svc['root'],'job','http://fixture','generated','session',[])
        fast_meta=next(r for r in self.status()['requests'] if r['id']=='fast_inj')
        self.assertEqual(fast_meta['native_inbox'],'delivered')
