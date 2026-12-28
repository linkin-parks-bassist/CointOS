import pytest
import asyncio
import contextlib
import json
import os
import pty
import select
import signal
import subprocess
import sys
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from cointos_scheduler import client, model, scheduler, service, store


async def start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, 'http://127.0.0.1:' + str(port)


class Storage(unittest.TestCase):
    def test_transaction_rollback_replay_and_delivery_cursors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = store.initialize(directory)
            with self.assertRaises(RuntimeError), store.transaction(root) as db:
                store.put(db, 'x', 'a', {'id': 'a'})
                store.emit(db, 'a', 'changed', {})
                raise RuntimeError('interrupted')
            with contextlib.closing(store.connect(root)) as db:
                self.assertIsNone(store.get(db, 'x', 'a'))
                self.assertEqual(store.events(db), [])
            with store.transaction(root) as db:
                store.put(db, 'x', 'a', {'fingerprint': store.digest({'text': 'one'})})
                self.assertIsNotNone(store.replay(db, 'x', 'a', {'text': 'one'}))
                with self.assertRaises(ValueError):
                    store.replay(db, 'x', 'a', {'text': 'two'})
                first = store.emit(db, 'a', 'changed', {'value': 1})
                store.emit(db, 'b', 'changed', {'value': 2})
                self.assertEqual(store.events(db, 'a', first), [])

    @pytest.mark.slow
    def test_real_landlock_read_and_write_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            granted = root / 'granted'
            granted.mkdir()
            (granted / 'input').write_text('allowed')
            (root / 'private').write_text('denied')
            code = """
import json, sys
from pathlib import Path
from cointos_scheduler.confinement import restrict
root = Path(sys.argv[1])
granted = root / 'granted'
restrict([str(granted)], {'trees': [str(granted)]})
assert (granted / 'input').read_text() == 'allowed'
(granted / 'output').write_text('allowed')
for path, mode in [(root / 'private', 'r'), (root / 'outside', 'w')]:
    try:
        path.open(mode)
    except PermissionError:
        continue
    raise AssertionError('filesystem grant escaped')
"""
            subprocess.run([sys.executable, '-c', code, str(root)], check=True)


class Lottery(unittest.TestCase):
    def test_precedence_slice_owner_draw_and_no_historical_scores(self):
        a = {'id': 'a', 'owner': 'owner-a', 'priority': 1}
        b = {'id': 'b', 'owner': 'owner-b', 'priority': 1}
        self.assertEqual(scheduler.pick([a, b], 1, 10, 'a', 0), 'a')
        # Incumbent retains its current slice; priority changes lottery odds.
        heavy = {**b, 'priority': 9}
        self.assertEqual(scheduler.pick([a, heavy], 1, 10, 'a', 0), 'a')
        wins = sum(scheduler.pick([a, heavy], i, 1) == 'b' for i in range(4000))
        self.assertAlmostEqual(wins / 4000, 0.9, delta=0.03)
        self.assertEqual(scheduler.pick([a, b], 12, 10), scheduler.pick([{**a, 'spent': 99999}, b], 12, 10))
        winners = {scheduler.pick([a, b], i, 1) for i in range(40)}
        self.assertEqual(winners, {'a', 'b'})
        for bad in (0, -50, True, float('inf')):
            with self.assertRaises(ValueError):
                scheduler.pick([{**a, 'priority': bad}], 1, 1)


class API(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.config = {'backends': {'hosted': {'mode': 'request', 'location': 'hosted', 'model': 'fixture', 'url': 'http://127.0.0.1:1/v1'}}}
        self.patch = patch.object(service, 'ensure_worker')
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app = service.application(self.root / 'state', self.config, 'http://placeholder')
        self.runner, self.url = await start(self.app)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}

    async def call(self, path, body=None, headers=None):
        async with self.http.request('POST' if body is not None else 'GET', self.url + path,
                                     json=body, headers=headers or self.headers) as response:
            return response.status, await response.json()

    async def create(self):
        status, value = await self.call('/instances', {'id': 'one', 'backend': 'hosted', 'station': {'directory': str(self.work), 'tools': []}})
        self.assertEqual(status, 200)
        return value

    async def test_auth_create_replay_conflict_and_pause_survives_restart(self):
        async with self.http.get(self.url + '/instances') as response:
            self.assertEqual(response.status, 401)
        first = await self.create()
        self.assertEqual((await self.create())['session'], first['session'])
        status, _ = await self.call('/instances', {'id': 'one', 'backend': 'hosted', 'station': {'directory': str(self.work), 'tools': ['read']}})
        self.assertEqual(status, 400)
        await self.call('/instances/one/pause', {})
        replacement = service.application(self.root / 'state', self.config, self.url)
        with contextlib.closing(store.connect(replacement['service']['root'])) as db:
            self.assertEqual(store.require(db, 'instances', 'one')['state'], 'paused')

    async def test_request_keys_messages_and_cancelled_receipts(self):
        await self.create()
        a = (await self.call('/instances/one/inputs', {'id': 'input', 'text': 'original'}))[1]
        b = (await self.call('/instances/one/inputs', {'id': 'input', 'text': 'original'}))[1]
        self.assertEqual(a, b)
        self.assertEqual((await self.call('/instances/one/inputs', {'id': 'input', 'text': 'different'}))[0], 400)
        message = (await self.call('/instances/one/inputs', {'text': 'peer input'}))[1]
        self.assertEqual(message['mode'], 'inject')
        await self.call('/instances/one/delete', {})
        records = (await self.call('/instances/one/requests'))[1]
        self.assertEqual({item['state'] for item in records}, {'cancelled'})
        self.assertEqual((await self.call('/instances/one/inputs', {'text': 'after delete'}))[0], 400)
        self.assertEqual((await self.call('/instances/one/resume', {}))[0], 400)

    async def test_gateway_stream_replay_and_upstream_failure_are_distinct(self):
        received = []
        received_headers = []
        async def upstream(request):
            received_headers.append(dict(request.headers))
            received.append(await request.json())
            return web.Response(body=b'data: {"choices":[{"delta":{"content":"fixture"}}]}\n\ndata: [DONE]\n\n', content_type='text/event-stream')
        app = web.Application()
        app.router.add_post('/v1/chat/completions', upstream)
        runner, url = await start(app)
        self.addAsyncCleanup(runner.cleanup)
        self.app['service']['config']['backends']['hosted']['url'] = url + '/v1'
        self.app['service']['config']['backends']['hosted'].update(body_defaults={'assistant': 'test-identity'}, message_prefix_field='cache_prefix_messages', session_header='x-opencode-session', headers={'User-Agent':'cointos-scheduler/test'})
        await self.create()
        headers = {'Authorization': 'Bearer ' + service.instance_token(self.app['service'], 'one')}
        payload = {'messages': [{'role': 'system', 'content': 'stable prefix'}, {'role': 'user', 'content': 'hello'}],
                   'runtime_prefix_messages': 1, 'runtime_context_digest': 'not-forwarded', 'stream': True}
        for _ in range(2):
            async with self.http.post(self.url + '/v1/chat/completions', json=payload, headers=headers) as response:
                self.assertIn('[DONE]', await response.text())
        self.assertEqual(len(received), 1)
        self.assertEqual(received_headers[0]['x-opencode-session'], 'one')
        self.assertEqual(received_headers[0]['User-Agent'], 'cointos-scheduler/test')
        self.assertEqual(received[0]['model'], 'fixture')
        self.assertEqual(received[0]['cache_prefix_messages'], 1)
        self.assertEqual(received[0]['assistant'], 'test-identity')
        self.assertFalse(any(key.startswith('runtime_') for key in received[0]))
        self.app['service']['config']['backends']['hosted']['url'] = 'http://127.0.0.1:1/v1'
        payload['messages'][0]['content'] = 'new uncertain request'
        async with self.http.post(self.url + '/v1/chat/completions', json=payload, headers=headers) as response:
            self.assertEqual(response.status, 503)
            self.assertIn('backend configuration', await response.text())
        self.app['service']['config']['backends']['hosted']['url'] = url + '/v1'
        async with self.http.post(self.url + '/v1/chat/completions', json=payload, headers=headers) as response:
            self.assertEqual(response.status,200)
            self.assertIn('[DONE]',await response.text())
        self.assertEqual(len(received),2)
        self.assertEqual((await self.call('/instances/one'))[1]['generation'],0)

    async def test_single_controller_and_backend_binding(self):
        await self.create()
        duplicate = web.AppRunner(service.application(self.root / 'state', self.config, self.url))
        with self.assertRaisesRegex(RuntimeError, 'another controller'):
            await duplicate.setup()
        changed = json.loads(json.dumps(self.config))
        changed['backends']['hosted']['model'] = 'different'
        replacement = service.application(self.root / 'state', changed, self.url)
        with patch.object(service, 'process_alive', return_value=False):
            with contextlib.closing(store.connect(self.root / 'state')) as db:
                instance = store.require(db, 'instances', 'one')
            await service.reconcile_backend(replacement['service'], instance)
        with contextlib.closing(store.connect(self.root / 'state')) as db:
            updated = store.require(db, 'instances', 'one')
        self.assertEqual(updated['session'], instance['session'])
        self.assertEqual(updated['generation'], instance['generation'] + 1)
        self.assertEqual(updated['backend_signature'], service.backend_signature(changed['backends']['hosted']))

    async def test_local_only_station_refuses_hosted(self):
        status, body = await self.call('/instances', {'id': 'private', 'backend': 'hosted',
            'station': {'directory': str(self.work), 'tools': [], 'local_only': True}})
        self.assertEqual(status, 400, body)
        self.assertIn('local', body['error'])

    async def test_raw_http_cancel_does_not_claim_native_step_capability(self):
        with self.assertRaises(ValueError):
            model.validate({'mode': 'step', 'location': 'local', 'model': 'x', 'url': 'http://localhost'})
        model.validate({'mode': 'request', 'location': 'local', 'model': 'x', 'url': 'http://localhost'})


@pytest.mark.slow
class NativeOpenCode(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless((Path.home() / '.opencode/bin/opencode').is_file(), 'pinned native OpenCode unavailable')
    async def test_real_daemon_real_native_session_and_controller_replacement(self):
        with tempfile.TemporaryDirectory(prefix='runtime-native-') as directory:
            root = Path(directory)
            workspace = root / 'workspace'
            workspace.mkdir()
            received = []
            async def upstream(request):
                body = await request.json()
                received.append(body)
                data = {'id': 'chatcmpl-fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'fixture',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Native fixture completed.'}, 'finish_reason': None}]}
                end = {**data, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}
                return web.Response(text='data: ' + json.dumps(data) + '\n\ndata: ' + json.dumps(end) + '\n\ndata: [DONE]\n\n', content_type='text/event-stream')
            upstream_app = web.Application()
            upstream_app.router.add_post('/v1/chat/completions', upstream)
            upstream_runner, upstream_url = await start(upstream_app)
            config = {'poll_seconds': 0.05, 'backends': {'fixture': {'mode': 'request', 'location': 'hosted',
                'model': 'fixture', 'url': upstream_url + '/v1', 'context': 8192, 'output': 1000}}}
            app = service.application(root / 'state', config, 'http://placeholder')
            runner, url = await start(app)
            app['service']['url'] = url
            store.atomic_json(root / 'state/controller.json', {'url': url, 'config': app['service']['config']})
            try:
                instance = service.create(app['service'], {'id': 'native', 'backend': 'fixture',
                    'station': {'directory': str(workspace), 'tools': []}})
                service.submit(app['service'], 'native', {'id': 'first', 'text': 'Return Native fixture completed.'})
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        current = store.require(db, 'requests', 'first')
                        agent = store.require(db, 'instances', 'native')
                    if current['state'] in ('complete', 'interrupted'):
                        break
                    await asyncio.sleep(.05)
                if current['state'] != 'complete':
                    logs = '\n'.join(path.read_text(errors='replace') for path in (root / 'state/instances/native').glob('*.log'))
                    self.fail(f'native execution did not complete: {current}\n{logs[-6000:]}')
                self.assertTrue(received)
                self.assertEqual(received[0]['messages'][-1]['content'], 'Return Native fixture completed.')
                # A real terminal client must attach to this exact server/session and
                # closing it must leave the daemon and model request count unchanged.
                master, slave = pty.openpty()
                viewer = subprocess.Popen([sys.executable, '-m', 'cointos_scheduler.cli', 'attach', 'native',
                    '--root', str(root / 'state')], stdin=slave, stdout=slave, stderr=slave,
                    env={**os.environ, 'TERM': 'xterm-256color'}, start_new_session=True)
                os.close(slave)
                screen = b''
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        ready, _, _ = await asyncio.to_thread(select.select, [master], [], [], .1)
                        if ready:
                            try:
                                screen += os.read(master, 65536)
                            except OSError:
                                break
                        if b'Native fixture completed' in screen:
                            break
                    self.assertIn(b'Native fixture completed', screen)
                finally:
                    if viewer.poll() is None:
                        os.killpg(viewer.pid, signal.SIGTERM)
                    await asyncio.to_thread(viewer.wait)
                    os.close(master)
                self.assertEqual(len(received), 1)
                self.assertTrue(service.process_alive(agent['pid'], agent['process_started']))
                pid = agent['pid']
                await runner.cleanup()
                self.assertTrue(service.process_alive(pid, agent['process_started']))
                self.assertEqual(agent['session'], instance['session'])
                replacement = service.application(root / 'state', config, url)
                new_runner = web.AppRunner(replacement)
                await new_runner.setup()
                new_site = web.TCPSite(new_runner, '127.0.0.1', int(url.rsplit(':', 1)[1]))
                await new_site.start()
                service.submit(replacement['service'], 'native', {'id': 'second', 'text': 'Second retained-session request.'})
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        second = store.require(db, 'requests', 'second')
                        adopted = store.require(db, 'instances', 'native')
                    if second['state'] == 'complete':
                        break
                    await asyncio.sleep(.05)
                self.assertEqual(second['state'], 'complete')
                self.assertEqual(adopted['pid'], pid)
                self.assertEqual(adopted['session'], instance['session'])
                users = [item for item in received[-1]['messages'] if item['role']=='user']
                self.assertEqual(len(users), 2)
                await service.control(replacement['service'], 'native', 'pause')
                os.killpg(pid, 9)
                child = app['service']['children'].get('native')
                if child:
                    await asyncio.to_thread(child.wait)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        restored = store.require(db, 'instances', 'native')
                    if restored.get('pid') != pid and restored.get('server_url') != adopted.get('server_url'):
                        break
                    await asyncio.sleep(.05)
                self.assertNotEqual(restored['pid'], pid)
                self.assertEqual(restored['state'], 'paused')
                self.assertEqual(restored['session'], instance['session'])
                with contextlib.closing(store.reader(root / 'state')) as db:
                    deaths = store.events(db, 'native', kind='daemon.died')
                self.assertEqual([event['data']['pid'] for event in deaths], [pid])
                service.submit(replacement['service'], 'native', {'id': 'third', 'text': 'Third restored-session request.'})
                await service.control(replacement['service'], 'native', 'resume')
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    with contextlib.closing(store.connect(root / 'state')) as db:
                        third = store.require(db, 'requests', 'third')
                    if third['state'] == 'complete':
                        break
                    await asyncio.sleep(.05)
                self.assertEqual(third['state'], 'complete')
                self.assertEqual(len([item for item in received[-1]['messages'] if item['role']=='user']), 3)
                await service.control(replacement['service'], 'native', 'delete')
                await new_runner.cleanup()

            finally:
                await service.control(app['service'], 'native', 'delete')
                await runner.cleanup()
                await upstream_runner.cleanup()
                await asyncio.sleep(.1)
