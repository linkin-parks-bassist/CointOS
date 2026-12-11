import asyncio
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cointos_scheduler import model


class NativeStepCancellation(unittest.IsolatedAsyncioTestCase):
    async def test_cancellation_settles_accepted_native_work_before_unlock_and_does_not_emit(self):
        entered, finish = threading.Event(), threading.Event()
        lock = asyncio.Lock()
        emitted = []
        calls = []
        def step(*args):
            calls.append('native')
            entered.set()
            finish.wait(3)
            return {'state': {'generated': [1]}, 'done': False, 'chunks': ['accepted']}
        async def emit(data):
            emitted.append(data)
        async def dispatch():
            async with lock:
                return await model.step({}, 'owner', {}, None, emit)
        with patch.object(model, 'adapter', return_value=SimpleNamespace(step=step)):
            task = asyncio.create_task(dispatch())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(lock.locked())
            finally:
                finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertFalse(lock.locked())
        self.assertEqual(calls, ['native'])
        self.assertEqual(emitted, [])
