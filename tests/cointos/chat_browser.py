"""Run explicitly with pytest and Node Playwright (Chromium installed locally)."""
import asyncio
from pathlib import Path
import shutil
import subprocess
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

    async def test_header(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        process = await asyncio.create_subprocess_exec('node', Path(__file__).with_suffix('.cjs'),
                                                       self.url, 'header')
        self.assertEqual(await asyncio.wait_for(process.wait(), 30), 0)

    async def test_images(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        path = '/dashboard/chat/'
        origin = {'Origin': self.url}
        png = Path(service.__file__).with_name('chat-512.png').read_bytes()
        source = self.work / 'icon.png'
        source.write_bytes(png)
        await self.post('/tools/send_message', {'to': 'mailbox:dashboard-chat', 'text': 'Here is the icon.',
                                                'attachments': [{'path': str(source)}]}, self.actor_headers('planner'))
        original, = await test_chat.Chat.get(self, path + 'messages?to=planner')
        await self.post(path + 'messages', {'id': 'answer', 'to': 'planner', 'text': 'Looks good!',
                                           'reply_to': original['id']}, origin)
        process = await asyncio.create_subprocess_exec('node', Path(__file__).with_suffix('.cjs'),
                                                       self.url, 'images')
        self.assertEqual(await asyncio.wait_for(process.wait(), 30), 0)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Requires ffmpeg with libvpx')
    async def test_media(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        (self.work / 'photo.png').write_bytes(Path(service.__file__).with_name('chat-192.png').read_bytes())
        (self.work / 'notes.pdf').write_bytes(b'%PDF-1.4')
        (self.work / 'broken.jpg').write_bytes(b'not an image')
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10',
                        '-t', '3', '-c:v', 'libvpx', '-threads', '2', str(self.work / 'clip.webm')], check=True)
        files = ['photo.png', 'clip.webm', 'notes.pdf', 'broken.jpg']
        await self.post('/tools/send_message', {'to': 'mailbox:dashboard-chat', 'text': 'Photo and video',
                        'attachments': [{'path': str(self.work / name)} for name in files]}, self.actor_headers('planner'))
        process = await asyncio.create_subprocess_exec('node', Path(__file__).with_suffix('.cjs'),
                                                       self.url, 'media', self.work)
        self.assertEqual(await asyncio.wait_for(process.wait(), 30), 0)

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
