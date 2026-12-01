"""Generated public-control recovery checks; no native processes or GPU."""
import os
import unittest
import time
from unittest.mock import Mock,patch
from cointos_scheduler import service,store,worker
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
        self.svc['worker_backoff']={'job':{'failures':8,'retry_at':0,'stable_at':time.monotonic()+60}}
        with patch.object(service,'watch_worker'):
            ENSURE_WORKER(self.svc,self.status()['instance'])
            self.assertIn('job',self.svc['worker_backoff'])
            self.svc['worker_backoff']['job']['stable_at']=time.monotonic()-1
            ENSURE_WORKER(self.svc,self.status()['instance'])
            self.assertNotIn('job',self.svc['worker_backoff'])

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
        self.assertEqual(self.svc['worker_backoff']['job']['failures'],2)
        self.assertGreater(self.svc['worker_backoff']['job']['retry_at'],time.monotonic())
        with store.transaction(self.svc['root']) as db:
            self.assertEqual(len([e for e in store.events(db,'job') if e['kind']=='daemon.died']),2)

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
