"""A healthy info endpoint must not conceal a wedged serialized inference gate."""
import asyncio
import subprocess
import threading
import unittest
from unittest.mock import patch

from cointos_scheduler import engine
from tests.scheduler.test_halogen_owner_cache import FakeEngine, install_fake


class EngineHealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_waits_for_inference_gate_without_mutating_owner(self):
        entered=asyncio.Event();release=asyncio.Event()
        async def generate(ids,maximum,kw):
            entered.set()
            await release.wait()
        fake=FakeEngine(on_generate=generate)
        call=install_fake(fake)
        await call('select',lane=0,owner='fixture')
        generation=asyncio.create_task(call('prefill',lane=0,tokens=[1,2],held=0,max_input_tokens=4))
        try:
            await asyncio.wait_for(entered.wait(),1)
            self.assertEqual((await call('info'))['result']['owners'],['fixture'])
            operation=(await call('info'))['result']['control_operation']
            self.assertEqual((operation['op'],operation['phase']),('prefill','generating'))
            probe=asyncio.create_task(call('health'))
            await asyncio.sleep(.02)
            self.assertFalse(probe.done())
            release.set()
            await asyncio.wait_for(generation,1)
            self.assertEqual(await asyncio.wait_for(probe,1),{'result':{'ok':True}})
            self.assertEqual((await call('info'))['result']['owners'],['fixture'])
            self.assertIsNone((await call('info'))['result']['control_operation'])
        finally:
            release.set()
            await generation

    def test_only_failed_control_liveness_recycles_container(self):
        config={'container':'generated-engine'}
        stop=threading.Event()
        with patch.object(engine,'ensure'),patch.object(engine,'info',return_value={'control_operation':{'op':'prefill'}}), \
             patch.object(engine,'control_health',side_effect=TimeoutError), \
             patch.object(engine.subprocess,'run') as recycle:
            with self.assertRaisesRegex(RuntimeError,'prefill'):engine.supervise(config,stop)
            self.assertEqual(recycle.call_args.args[0],['podman','stop','--time','5','generated-engine'])
        with patch.object(engine,'ensure'),patch.object(engine,'info',side_effect=TimeoutError), \
             patch.object(engine.subprocess,'run') as recycle:
            with self.assertRaises(TimeoutError):engine.supervise(config,stop)
            recycle.assert_not_called()  # Model initialization has not established readiness.
        stop.set()
        with patch.object(engine,'ensure'),patch.object(engine,'info'), \
             patch.object(engine,'control_health',side_effect=TimeoutError), \
             patch.object(engine.subprocess,'run') as recycle:
            with self.assertRaises(RuntimeError):engine.supervise(config,stop)
            recycle.assert_not_called()


    def test_failed_container_start_backs_off_then_caps(self):
        self.assertEqual([engine.retry_delay({},n,False) for n in (1,2,3,4,5,6,9)],[3,6,12,24,48,60,60])
        self.assertEqual(engine.retry_delay({'retry_seconds':1,'retry_max_seconds':10},6,False),10)
        self.assertEqual(engine.retry_delay({},7,True),3)
        self.assertEqual(engine.retry_delay({'poll_seconds':5},3,True),5)

    def test_main_delays_recreate_while_container_is_exited(self):
        class FakeStop:
            def __init__(self):self.delays=[]
            def is_set(self):return len(self.delays)>=3
            def wait(self,delay):self.delays.append(delay)
        fake=FakeStop()
        import sys,tempfile
        from pathlib import Path
        with tempfile.NamedTemporaryFile('w',suffix='.json',delete=False) as handle:
            handle.write('{"container":"generated-engine"}');path=handle.name
        with patch.object(sys,'argv',['engine','--config',path]),patch.object(engine.threading,'Event',lambda:fake), \
             patch.object(engine,'supervise',side_effect=RuntimeError('refusing to pin')), \
             patch.object(engine,'state',return_value={'State':{'Running':False}}), \
             patch.object(engine.subprocess,'run') as podman:
            engine.main()
            self.assertEqual(fake.delays,[3,6,12])
        podman.assert_called_with(['podman','stop','--time','60','generated-engine'],stdout=subprocess.DEVNULL)
        Path(path).unlink()


if __name__=='__main__':unittest.main()
