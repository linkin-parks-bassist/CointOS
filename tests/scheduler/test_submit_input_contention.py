"""Durable input admission must not block unrelated controller activity."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from unittest.mock import AsyncMock, PropertyMock

from aiohttp.test_utils import make_mocked_request

from cointos_scheduler import service, store


class SubmitInputContention(unittest.IsolatedAsyncioTestCase):
    async def test_http_inputs_uses_async_admission(self):
        value = {'id': 'input', 'state': 'queued'}
        svc = {'token': 'generated-token'}
        request = make_mocked_request(
            'POST', '/instances/actor/inputs',
            headers={'Authorization': 'Bearer generated-token'},
            app={'service': svc})
        request.json = AsyncMock(return_value={'id': 'input', 'text': 'test'})
        with patch.object(type(request), 'can_read_body', new_callable=PropertyMock, return_value=True), \
                patch.object(service, 'submit_input_async', new_callable=AsyncMock, return_value=value) as submit:
            response = await service.handle(request)
        self.assertEqual(response.status, 200)
        submit.assert_awaited_once_with(svc, 'actor', {'id': 'input', 'text': 'test'})

    async def test_writer_wait_keeps_loop_live_and_only_notifies_after_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db, 'instances', 'actor',
                          {'id': 'actor', 'state': 'idle', 'backend': 'local'})
            svc = {'root': root, 'input_notices': set()}
            # The timer prevents an event-loop regression from wedging the test.
            held = threading.Event()
            release = threading.Event()

            def hold_writer():
                with store.transaction(root):
                    held.set()
                    release.wait(1)

            thread = threading.Thread(target=hold_writer)
            thread.start()
            self.assertTrue(held.wait(1))
            body = {'id': 'input', 'text': 'generated test input'}
            with patch.object(service, 'ensure_worker') as ensure:
                task = asyncio.create_task(service.submit_input_async(svc, 'actor', body))
                try:
                    await asyncio.sleep(0.02)
                    self.assertFalse(task.done(), 'writer wait blocked the controller loop')
                    self.assertEqual(svc['input_notices'], set())
                    ensure.assert_not_called()
                    with contextlib.closing(store.connect(root)) as db:
                        self.assertIsNone(store.get(db, 'requests', 'input'))
                    release.set()
                    value = await asyncio.wait_for(task, 2)
                    self.assertEqual(value['state'], 'queued')
                    self.assertEqual(svc['input_notices'], {'actor'})
                    ensure.assert_called_once()
                    with contextlib.closing(store.connect(root)) as db:
                        self.assertEqual(store.require(db, 'requests', 'input'), value)
                        self.assertEqual(len(store.events(db, 'actor', kind='request.accepted')), 1)
                    # A lost acknowledgement replays the durable receipt without
                    # creating another accepted event or spawning a second worker.
                    self.assertEqual(await service.submit_input_async(svc, 'actor', body), value)
                    ensure.assert_called_once()
                finally:
                    release.set()
                    await asyncio.gather(task, return_exceptions=True)
                    thread.join(2)

    async def test_stopped_instance_still_rejects_without_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db, 'instances', 'actor',
                          {'id': 'actor', 'state': 'stopped', 'backend': 'local'})
            svc = {'root': root, 'input_notices': set()}
            with self.assertRaisesRegex(ValueError, 'stopped'):
                await service.submit_input_async(svc, 'actor', {'id': 'input', 'text': 'test'})
            with contextlib.closing(store.connect(root)) as db:
                self.assertIsNone(store.get(db, 'requests', 'input'))
            self.assertEqual(svc['input_notices'], set())

    async def test_existing_control_lock_preserves_a_stop_before_admission(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            lock = asyncio.Lock()
            svc = {'root': root, 'input_notices': set(), 'control_locks': {'actor': lock}}
            with store.transaction(root) as db:
                store.put(db, 'instances', 'actor',
                          {'id': 'actor', 'state': 'idle', 'backend': 'local'})
            await lock.acquire()
            task = asyncio.create_task(service.submit_input_async(
                svc, 'actor', {'id': 'input', 'text': 'test'}))
            try:
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                with store.transaction(root) as db:
                    store.put(db, 'instances', 'actor',
                              {'id': 'actor', 'state': 'stopped', 'backend': 'local'})
            finally:
                lock.release()
            with self.assertRaisesRegex(ValueError, 'stopped'):
                await task
            self.assertEqual(svc['input_notices'], set())


if __name__ == '__main__':
    unittest.main()
