"""Requested shutdown completes even when an owned process ignores SIGTERM."""
import pytest
import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from cointos_scheduler import processes,service,store

pytestmark = pytest.mark.slow

STUBBORN="import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print(os.getpid(),flush=True);time.sleep(60)"

class ProcessShutdown(unittest.TestCase):
    def launch(self,code):
        child=subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.PIPE,text=True,start_new_session=True)
        self.addCleanup(child.stdout.close)
        def cleanup():
            with contextlib.suppress(ProcessLookupError):os.killpg(child.pid,signal.SIGKILL)
            child.wait(timeout=1)
        self.addCleanup(cleanup)
        return child

    def test_owned_and_adopted_stubborn_processes_are_reaped(self):
        for adopted in (False,True):
            child=self.launch(STUBBORN);self.assertEqual(int(child.stdout.readline()),child.pid)
            start=time.monotonic()
            processes.stop(child.pid,process=None if adopted else child,group=True,grace=.03)
            child.wait(timeout=1)
            self.assertLess(time.monotonic()-start,1)
            self.assertEqual(child.returncode,-signal.SIGKILL)

    def test_group_children_are_removed_even_if_the_leader_exits_first(self):
        code='import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",'+repr(STUBBORN)+']);time.sleep(60)'
        leader=self.launch(code);descendant=int(leader.stdout.readline())
        processes.stop(leader.pid,process=leader,group=True,grace=.03)
        deadline=time.monotonic()+1
        while processes.alive(descendant) and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(processes.alive(descendant))


class CanonicalStop(unittest.IsolatedAsyncioTestCase):
    async def test_stubborn_worker_cannot_hold_the_control_lock_forever(self):
        with tempfile.TemporaryDirectory() as temp:
            svc=service.application(Path(temp)/'state',{'backends':{'local':{'mode':'request','location':'local','url':'http://fixture.invalid','model':'fixture'}}},'http://fixture.invalid')['service']
            with patch.object(service,'ensure_worker'):
                service.create(svc,{'id':'generated','backend':'local','station':{'directory':temp,'tools':[]}})
                service.submit_input(svc,'generated',{'id':'pending','text':'Generated retained work'})
            child=subprocess.Popen([sys.executable,'-c',STUBBORN],stdout=subprocess.PIPE,text=True,start_new_session=True)
            try:
                self.assertEqual(int(child.stdout.readline()),child.pid)
                with store.transaction(svc['root']) as db:
                    instance=store.require(db,'instances','generated');instance.update(pid=child.pid,process_started=Path(f'/proc/{child.pid}/stat').read_text().split(') ',1)[1].split()[19]);store.put(db,'instances','generated',instance)
                svc['children']['generated']=child
                with patch.object(processes,'STOP_GRACE_SECONDS',.03):
                    import asyncio
                    result=await asyncio.wait_for(service.control(svc,'generated','stop','explicit-stop'),1)
                self.assertEqual(result['state'],'stopped');self.assertEqual(child.returncode,-signal.SIGKILL)
                replay=await service.control(svc,'generated','stop','explicit-stop')
                self.assertEqual(replay['state'],'stopped')
                with contextlib.closing(store.connect(svc['root'])) as db:
                    self.assertEqual(store.require(db,'requests','pending')['state'],'cancelled')
                    self.assertEqual(store.require(db,'commands','explicit-stop')['state'],'applied')
            finally:
                with contextlib.suppress(ProcessLookupError):os.killpg(child.pid,signal.SIGKILL)
                child.wait(timeout=1);child.stdout.close()
