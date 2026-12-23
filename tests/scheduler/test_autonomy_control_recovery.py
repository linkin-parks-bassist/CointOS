"""Generated public-control recovery checks; no native processes or GPU."""
import os
import unittest
import time
from unittest.mock import Mock,patch
from cointos_scheduler import service,store,worker,worker_recovery
from tests.scheduler import test_wait_admission as fixtures

ENSURE_WORKER=service.ensure_worker


class ControlRecovery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.WaitAdmission.asyncSetUp
    status=fixtures.WaitAdmission.status

    async def test_stop_resume_preserves_failed_work_without_stale_retry_delay(self):
        for index,state in enumerate(['interrupted','failed']):
            with self.subTest(state=state):
                with store.transaction(self.svc['root']) as db:
                    request=store.require(db,'requests','active')
                    request.update(state=state,retry_at=time.time()+86400,attempts=100)
                    store.put(db,'requests','active',request)
                    instance=store.require(db,'instances','job')
                    instance.update(awaiting_event=True,blocking_wait=True,wait_after_requests=['active'])
                    store.put(db,'instances','job',instance)
                await service.control(self.svc,'job','stop','stop-'+str(index))
                self.assertFalse(self.status()['instance'].get('blocking_wait'))
                self.assertEqual(self.status()['requests'][0]['state'],'cancelled')
                await service.control(self.svc,'job','resume','resume-'+str(index))
                with store.transaction(self.svc['root']) as db:request=store.require(db,'requests','active')
                self.assertEqual(request['state'],'queued')
                self.assertTrue(request['recovery'])
                self.assertNotIn('retry_at',request)
                self.assertNotIn('attempts',request)

    async def test_healthy_owned_worker_clears_only_mature_crash_backoff(self):
        child=Mock(pid=123,poll=Mock(return_value=None));self.svc['children']['job']=child
        with store.transaction(self.svc['root']) as db:
            instance=store.require(db,'instances','job')
            instance['worker_recovery']={'failures':2,'stable_at':time.time()+60}
            store.put(db,'instances','job',instance)
        with patch.object(service,'watch_worker'):
            ENSURE_WORKER(self.svc,self.status()['instance'])
            self.assertIn('worker_recovery',self.status()['instance'])
            with store.transaction(self.svc['root']) as db:
                instance=store.require(db,'instances','job')
                instance['worker_recovery']['stable_at']=time.time()-1
                store.put(db,'instances','job',instance)
            ENSURE_WORKER(self.svc,self.status()['instance'])
            self.assertNotIn('worker_recovery',self.status()['instance'])

    async def test_registered_crash_loop_is_paced_and_duplicate_death_is_ignored(self):
        with patch.object(service,'ensure_worker'):
            for pid in [1001,1002]:
                self.svc['children']['job']=Mock(pid=pid,poll=Mock(return_value=1))
                with store.transaction(self.svc['root']) as db:
                    instance=store.require(db,'instances','job')
                    instance.update(pid=pid,process_started=pid)
                    store.put(db,'instances','job',instance)
                await service.reconcile_death(self.svc,'job',pid)
                await service.reconcile_death(self.svc,'job',pid)
        self.assertEqual(self.status()['instance']['worker_recovery']['failures'],2)
        self.assertGreater(self.status()['instance']['worker_recovery']['retry_at'],time.time())
        with store.transaction(self.svc['root']) as db:
            self.assertEqual(len([e for e in store.events(db,'job') if e['kind']=='daemon.died']),2)

    async def test_crash_loop_stops_durably_until_explicit_resume(self):
        for pid in [1001,1002,1003]:
            with store.transaction(self.svc['root']) as db:
                instance=store.require(db,'instances','job')
                instance.update(pid=pid,process_started=pid)
                store.put(db,'instances','job',instance)
            with patch.object(service,'ensure_worker'):
                await service.reconcile_death(self.svc,'job',pid)
                await service.reconcile_death(self.svc,'job',pid)
        instance=self.status()['instance']
        self.assertTrue(instance['worker_recovery']['blocked'])
        self.assertEqual(instance['state'],'failed')
        # A replacement controller has no process-local recovery counters.
        restarted={**self.svc,'children':{}}
        with patch.object(service.subprocess,'Popen') as launch:
            ENSURE_WORKER(restarted,instance)
            launch.assert_not_called()
        with store.transaction(self.svc['root']) as db:
            events=[e for e in store.events(db,'job') if e['kind']=='daemon.crash_loop']
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['data']['failures'],3)
        self.assertFalse(events[0]['data']['retrying'])
        await service.control(self.svc,'job','resume','explicit-recovery')
        self.assertNotIn('worker_recovery',self.status()['instance'])
        self.assertEqual(self.status()['requests'][0]['state'],'queued')

    async def test_native_cutoff_and_worker_exit_share_one_failure_receipt(self):
        with store.transaction(self.svc['root']) as db:
            instance=store.require(db,'instances','job')
            instance.update(state='paused',pid=1001,process_started=1001)
            for _ in range(3):worker_recovery.failed(db,instance,self.svc['config'],component='native')
        with patch.object(service,'ensure_worker'):
            await service.reconcile_death(self.svc,'job',1001)
            await service.reconcile_death(self.svc,'job',1001)
        self.assertEqual(self.status()['instance']['state'],'paused')
        self.assertEqual(self.status()['instance']['worker_recovery']['failures'],3)
        with store.transaction(self.svc['root']) as db:
            events=store.events(db,'job')
        self.assertEqual(sum(e['kind']=='daemon.crash_loop' for e in events),1)
        self.assertEqual(sum(e['kind']=='daemon.died' for e in events),1)

    async def test_native_session_setup_failure_really_uses_backoff(self):
        from tests.scheduler.test_worker_recovery import _setup_instance
        root,instance=_setup_instance(self.svc['root'].parent/'setup-fixture','setup-job')
        process=Mock(pid=12345,poll=Mock(return_value=None))
        with patch.dict(os.environ,{'COINTOS_SCHEDULER_INSTANCE_TOKEN':'generated'}), \
             patch.object(worker,'launch',return_value=(process,'http://generated',{})), \
             patch.object(worker,'_setup_native_session',side_effect=[RuntimeError('generated setup failure'),SystemExit('fixture loop guard')]), \
             patch.object(worker.processes,'stop') as stopped, \
             patch.object(worker,'_sleep_paced',return_value=False) as paced:
            worker.work(root,instance['id'])
        self.assertEqual(paced.call_count,1)
        self.assertGreater(paced.call_args.args[2],0)
        stopped.assert_called()

    async def test_late_death_after_deliberate_stop_rebind_resume_is_not_daemon_death(self):
        with store.transaction(self.svc['root']) as db:
            instance=store.require(db,'instances','job')
            instance.update(pid=4242,process_started=4242)
            store.put(db,'instances','job',instance)
        with patch.object(service,'process_alive',return_value=True), \
             patch.object(service.processes,'stop',return_value=None), \
             patch.object(worker,'_reconcile_credentials',return_value=None):
            await service.control(self.svc,'job','stop','planned-stop')
        service.rebind(self.svc,'job',{'id':'planned-backend','backend':'fixture'})
        await service.control(self.svc,'job','resume','planned-resume')
        # The pidfd death callback queued during stop can run only after
        # resume has returned the instance to idle while the old pid is still
        # recorded; it must not be reported as a worker crash.
        await service.reconcile_death(self.svc,'job',4242)
        instance=self.status()['instance']
        self.assertEqual(instance['state'],'idle')
        self.assertNotIn('worker_recovery',instance)
        with store.transaction(self.svc['root']) as db:
            self.assertFalse(any(e['kind']=='daemon.died' for e in store.events(db,'job')))
            instance=store.require(db,'instances','job')
            instance.update(pid=4243,process_started=4243)
            store.put(db,'instances','job',instance)
        # A real death of the replacement worker still alerts.
        await service.reconcile_death(self.svc,'job',4243)
        self.assertEqual(self.status()['instance']['worker_recovery']['failures'],1)
        with store.transaction(self.svc['root']) as db:
            died=[e for e in store.events(db,'job') if e['kind']=='daemon.died']
        self.assertEqual([e['data']['pid'] for e in died],[4243])
