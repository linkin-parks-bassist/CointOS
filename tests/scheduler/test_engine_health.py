"""A healthy info endpoint must not conceal a wedged serialized inference gate."""
import asyncio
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


if __name__=='__main__':unittest.main()
