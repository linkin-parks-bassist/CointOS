"""Run explicitly with pytest and Node Playwright (Chromium installed locally)."""
import asyncio
from pathlib import Path
import unittest

import pytest

from cointos import service, storage
from tests.cointos import test_chat


@pytest.mark.usefixtures('event_connections')
class Browser(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_chat.Chat.asyncSetUp
    post = test_chat.Chat.post
    actor_headers = test_chat.Chat.actor_headers
    child_headers = test_chat.Chat.child_headers
    spawn = test_chat.Chat.spawn

    async def test_tabs(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        with storage.transaction(state['root']) as db:
            for i in range(103):
                service.publish_tx(db, 'user.messages', 'message.sent',
                                   {'to': 'user', 'text': str(i)}, 'planner', f'seed-{i}')
        job = await self.spawn()
        await self.post('/dashboard/chat/messages', dict(to=job['id'], text='Archived', id='archive'),
                        {'Origin': self.url})
        await self.post('/tools/complete_job', {'result': 'Finished'}, self.child_headers(job))
        await self.post('/tick', {})
        process = await asyncio.create_subprocess_exec(
            'node', Path(__file__).with_suffix('.cjs'), self.url, job['id'],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        try:
            self.assertEqual(await asyncio.wait_for(process.stdout.readline(), 30), b'expire\n')
            await test_chat.expire_job(state)
            process.stdin.write(b'done\n')
            process.stdin.close()
            self.assertEqual(await asyncio.wait_for(process.wait(), 20), 0)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
