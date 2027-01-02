"""Exercise operator chat with the synthetic scheduler and real HTTP tool routes."""
import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import tempfile
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from aiohttp import web, ClientSession, UnixConnector
from aiohttp.test_utils import TestServer

from cointos import chat, context, service, storage
from tests.cointos import test_nested_ephemera as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


class Chat(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.NestedEphemera.asyncSetUp
    post = fixtures.NestedEphemera.post
    get = fixtures.NestedEphemera.get
    spawn = fixtures.NestedEphemera.spawn
    actor_headers = fixtures.NestedEphemera.actor_headers
    child_headers = fixtures.NestedEphemera.child_headers

    async def test_live_phases_follow_handoff_without_exposing_control_data(self):
        from cointos import context_control
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        old = service.execution(state, 'identity:planner')
        route = '/dashboard/chat/phases'
        with patch.object(service, 'runtime') as runtime:
            runtime.return_value = {old: {'phase': 'running', 'running': ['private']}}
            self.assertEqual((await self.get(route))['planner'], 'running')
            context_control.request(state, 'planner', old, 'private handoff')
            self.assertEqual((await self.get(route))['planner'], 'refreshing_context')
            for step, owner, expected in [
                    ('draining', old, 'refreshing_context'), ('creating', old, 'refreshing_context'),
                    ('bound', 'next', 'refreshing_context'), ('complete', 'next', 'idle'),
                    ('requested', 'replacement', 'waiting')]:
                with storage.transaction(state['root']) as db:
                    identity = storage.require(db, 'identities', 'planner')
                    identity['instance'] = owner
                    storage.put(db, 'identities', 'planner', identity)
                    storage.put(db, 'context_controls', 'planner',
                                dict(instance=old, execution='next', state=step))
                runtime.return_value = {'next': {'phase': 'idle'}, 'replacement': {'phase': 'waiting'}}
                self.assertEqual((await self.get(route))['planner'], expected)
            runtime.side_effect = ValueError('scheduler unavailable')
            self.assertEqual((await self.get(route))['planner'], 'unknown')
            with storage.transaction(state['root']) as db:
                identity['state'] = 'paused'
                storage.put(db, 'identities', 'planner', identity)
            self.assertNotIn('planner', await self.get(route))

    @pytest.mark.slow
    async def test_chat_media_curl_worker(self):
        """Exercise real HTTP auth and projection with the synthetic scheduler, including curl's served bytes."""
        import os
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        job = await self.spawn()
        source = self.work / 'hub.png'
        original = Path(chat.__file__).with_name('chat-512.png').read_bytes()
        source.write_bytes(original)
        request = dict(id='worker-image', to=chat.ADDRESS, text='Hub artwork', attachments=[dict(path=str(source))])

        async def curl(path, data=None):
            args = ['curl', '--silent', '--show-error', '--fail-with-body', '--max-time', '10']
            if data:
                args += ['-H', 'Authorization: ' + self.child_headers(job)['Authorization'], '--json', json.dumps(data)]
            process = await asyncio.create_subprocess_exec(*args, self.url + path, stdout=asyncio.subprocess.PIPE)
            result, _ = await process.communicate()
            self.assertEqual(process.returncode, 0, result[:512])
            return result

        prompt = await self.post("/dashboard/chat/messages", dict(id="image-request", to=job["id"],
                                  text="Send the artwork"), {"Origin": self.url})
        receipts = await asyncio.gather(*(curl('/tools/send_message', request) for _ in range(4)))
        receipt = json.loads(receipts[0])
        self.assertTrue(all(json.loads(r) == receipt for r in receipts))
        self.assertEqual(receipt['stream'], chat.STREAM)
        source.unlink()  # Neither a lost acknowledgement nor delivery may reopen the path.
        self.assertEqual(json.loads(await curl('/tools/send_message', request)), receipt)
        history = await curl('/dashboard/chat/messages?to=' + job['id'])
        incoming, message = json.loads(history)
        self.assertEqual(incoming["id"], prompt["id"])
        self.assertEqual((message['id'], message['text'], message['mine']), (receipt['id'], 'Hub artwork', False))
        info, = message['attachments']
        served = await curl(info['url'])
        self.assertEqual(served, original)
        self.assertEqual((info['sha256'], info['mime']), (hashlib.sha256(served).hexdigest(), 'image/png'))
        self.assertEqual([p.name for p in (state['root'] / 'chat-attachments').iterdir()], [info['id']])
        self.assertEqual(await self.get('/events?stream=user.messages'), [])
        if directory := os.environ.get('COINTOS_MEDIA_EVIDENCE'):
            out = Path(directory)
            (out / 'hub.png').write_bytes(served)
            (out / 'history.json').write_bytes(history)
            (out / 'receipt.json').write_bytes(receipts[0])
            print(f"curl worker POST x4 + lost ACK replay: {receipt['id']}; GET {info['url']} "
                  f"{len(served)} bytes sha256={info['sha256']} identical to cointos/chat-512.png")
        await expire_job(state)
        async with self.http.get(self.url + info['url']) as response:
            self.assertEqual(response.status, 404)
        self.assertFalse(list((state['root'] / 'chat-attachments').iterdir()))

    async def test_chat_media_both_directions(self):
        from cointos import chat_media
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        headers = self.actor_headers('planner')
        station = self.instances[service.execution(state, 'identity:planner')]['station']
        station.update(tools=['read', 'write'], filesystem_roots=[str(self.work)])
        origin = {'Origin': self.url}
        files = [('image.png', 'image/png', Path(chat.__file__).with_name('chat-192.png').read_bytes(), 'Caption'),
                 ('note.pdf', 'application/pdf', b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n', '')]
        for name, mime, data, caption in files:
            upload = self.url + '/dashboard/chat/attachments?name=' + name + '&to=planner&id=' + name
            async with self.http.post(upload, headers=origin, data=data) as response:
                self.assertEqual(response.status, 200)
                info = await response.json()
            self.assertEqual(info['mime'], mime)
            chat_media.reconcile(state['root'])  # Startup between staging and publication.
            async with self.http.post(upload, headers=origin, data=data) as response:
                self.assertEqual(await response.json(), info)
            async with self.http.post(upload, headers=origin, data=b'edited') as response:
                self.assertEqual(response.status, 400)
            async with self.http.get(self.url + info['url']) as response:
                self.assertEqual(response.status, 404)
            body = dict(to='planner', id=name, attachments=[{'id': info['id']}])
            if caption:
                body['text'] = caption
            path = '/dashboard/chat/messages'
            await self.post(path, dict(body, to='librarian'), origin, status=400)
            receipt = await self.post(path, body, origin)
            self.assertEqual(receipt, await self.post(path, body, origin))
            await self.post(path, dict(body, id='new'), origin, status=400)
            event = (await self.post('/tools/inbox', {}, headers))[-1]
            self.assertEqual(event['payload']['text'], caption)
            self.assertIn('read_attachment', context.brief(event, 'fixture'))
            target = self.work / name
            read = dict(event_id=receipt['id'], id=info['id'], destination=str(target))
            await self.post('/tools/read_attachment', read, self.actor_headers('librarian'), status=400)
            self.assertFalse(target.exists())
            self.assertEqual(await self.post('/tools/read_attachment', read, headers), info)
            self.assertEqual(target.read_bytes(), data)
            await self.post('/tools/read_attachment', read, headers, status=400)
            reply = dict(body, to=chat.ADDRESS, reply_to=receipt['id'], attachments=[dict(path=str(target))])
            await self.post('/tools/send_message', reply, headers)
            target.write_bytes(b'changed')
            await self.post('/tools/send_message', reply, headers)
            incoming, outgoing = (await self.get(path + '?to=planner'))[-2:]
            for row in (incoming, outgoing):
                self.assertEqual(row['text'], caption)
                projected, = row['attachments']
                self.assertEqual(projected['sha256'], hashlib.sha256(data).hexdigest())
                async with self.http.get(self.url + projected['url']) as response:
                    self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                    self.assertEqual(await response.read(), data)
            self.assertEqual(outgoing['reply_preview']['snippet'], caption or '[Attachment]')

    async def test_chat_media_interrupted_gc_and_atomic_publish(self):
        from cointos import chat_media
        state = self.app['service']
        root = state['root']
        state['config']['dashboard_local_controls'] = True
        folder = root / 'chat-attachments'
        origin = {'Origin': self.url}
        url = self.url + '/dashboard/chat/attachments?name=example.png&to=planner&id=gc'
        async with self.http.post(url, headers=origin, data=b'not an image') as response:
            staged = await response.json()
        self.assertEqual(staged['mime'], 'application/octet-stream')
        body = dict(id='tx', to='planner', attachments=[{'id': staged['id']}])
        put = storage.put

        def fail_binding(db, kind, key, record):
            if kind == chat_media.KIND:
                raise ValueError('generated attachment binding failure')
            return put(db, kind, key, record)

        with patch.object(storage, 'put', side_effect=fail_binding):
            await self.post('/dashboard/chat/messages', body, origin, status=400)
        self.assertFalse(await self.get('/dashboard/chat/messages?to=planner'))
        with storage.transaction(root) as db:
            record = storage.require(db, chat_media.KIND, staged['id'])
            self.assertEqual(record['events'], [])
            storage.put(db, chat_media.KIND, staged['id'], dict(record, created=0))
        with patch.object(chat_media, 'drain_unlinks'):
            chat_media.collect(root)
        self.assertTrue((folder / staged['id']).exists())
        await self.post('/dashboard/chat/messages', body, origin, status=400)
        chat_media.reconcile(root)
        self.assertFalse(list(folder.iterdir()))
        with storage.transaction(root) as db:
            for kind in ('chat_unlink', 'chat_upload', chat_media.KIND, 'chat_request'):
                self.assertEqual(storage.objects(db, kind), [])

    async def test_chat_media_order_rollback_and_legacy(self):
        from cointos import chat_media
        state = self.app['service']
        root = state['root']
        folder = root / 'chat-attachments'
        headers = self.actor_headers('planner')
        self.instances[service.execution(state, 'identity:planner')]['station']['filesystem_roots'] = [str(self.work)]
        refs = []
        for name in ('one', 'two'):
            path = self.work / name
            path.write_bytes(name.encode())
            refs.append(dict(path=str(path)))
        body = dict(id='pair', to=chat.ADDRESS, attachments=refs)
        for changes in (dict(to='librarian'), dict(reply_to='invalid'),
                        dict(attachments=[refs[0], dict(path=str(self.root / 'runtime-token'))])):
            await self.post('/tools/send_message', dict(body, **changes), headers, status=400)
        for setting in ('chat_message_bytes', 'chat_file_bytes', 'chat_reserve_bytes'):
            with patch.dict(state['config'], {setting: 2**62 if setting.endswith('reserve_bytes') else 2}):
                await self.post('/tools/send_message', body, headers, status=400)
            self.assertEqual(list(folder.iterdir()), [])
        await self.post('/tools/send_message', body, headers)
        for edited in (refs[::-1], refs[:1], []):
            await self.post('/tools/send_message', dict(body, text='changed' if not edited else '', attachments=edited),
                            headers, status=400)
        row, = await self.get('/dashboard/chat/messages?to=planner')
        self.assertEqual([f['name'] for f in row['attachments']], ['one', 'two'])
        key = 'a' * 32
        url = chat.ATTACHMENTS + key
        (folder / key).write_bytes(b'legacy')
        (folder / (key + '.json')).write_text(json.dumps(dict(name='old', url=url, size=6, mime='image/svg+xml')))
        service.publish(state, dict(stream=chat.STREAM, type='message.sent', payload=dict(to=chat.ADDRESS, text=url)), 'planner')
        chat_media.reconcile(root)
        old = (await self.get('/dashboard/chat/messages?to=planner'))[-1]
        self.assertEqual(old['attachments'][0]['mime'], 'application/octet-stream')
        await self.post('/tools/send_message', dict(to=chat.ADDRESS, text=url), self.actor_headers('librarian'))
        forged, = await self.get('/dashboard/chat/messages?to=librarian')
        self.assertNotIn('attachments', forged)
        self.assertEqual(forged['text'], url)

    async def test_operator_boundaries(self):
        for suffix in ('', '/agents', '/overview', '/metrics', '/messages?to=planner', '/stream?to=planner',
                       '/app/version', '/app/download'):
            async with self.http.get(self.url + '/dashboard/chat' + suffix) as response:
                self.assertEqual(response.status, 401)
        self.app['service']['config']['dashboard_local_controls'] = True
        async with self.http.get(self.url + '/dashboard/chat') as response:
            self.assertEqual(response.status, 200)
            self.assertIn('Agent chat', await response.text())
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        async with self.http.post(self.url + '/dashboard/chat/messages', json={},
                                  headers={'Origin': 'https://elsewhere.invalid'}) as response:
            self.assertEqual(response.status, 403)
        with self.assertRaises(web.HTTPForbidden):
            chat.restrict(SimpleNamespace(remote='192.0.2.1', host='localhost', method='GET'))
        with self.assertRaises(web.HTTPForbidden):
            chat.restrict(SimpleNamespace(remote='127.0.0.1', host='other.invalid', method='GET'))

    def publish(self, data, code=17, force=False):
        root = self.app['service']['root']
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            apk = build / 'android/app/build/outputs/apk/debug/app-debug.apk'
            apk.parent.mkdir(parents=True)
            apk.write_bytes(data)
            script = build / 'scripts/publish-hub-apk.sh'
            script.parent.mkdir()
            shutil.copy(Path(__file__).resolve().parents[2] / 'scripts' / script.name, script)
            argv = [script, root, str(code), f'1.{code}']
            if force:
                argv.insert(1, '--force')
            subprocess.run(argv, check=True, capture_output=True)

    @pytest.mark.slow  # Runs the actual shell publisher twice.
    async def test_hub_app(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        url = self.url + '/dashboard/chat/app/'
        for path in ('version', 'download'):
            async with self.http.get(url + path) as response:
                self.assertEqual(response.status, 404)
        data = bytes(range(256)) * 16384 + b'end'
        self.publish(data)
        async with self.http.get(url + 'version') as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(await response.json(), dict(versionCode=17, versionName='1.17', size=len(data),
                                                         sha256=hashlib.sha256(data).hexdigest()))
        async with self.http.get(url + 'download?path=../version.json') as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, 'application/vnd.android.package-archive')
            self.assertEqual(response.content_length, len(data))
            self.assertEqual(await response.read(), data)
        for path in ('version.json', 'app-debug.apk', 'download/..%2Fversion.json', 'version/extra'):
            async with self.http.get(url + path) as response:
                self.assertEqual(response.status, 404)
        self.publish(b'new', 18)
        async with self.http.get(url + 'version') as response:
            self.assertEqual((await response.json())['versionCode'], 18)
        # OTA compares versionCode only, so the publisher refuses an equal or older code and names both.
        for stale in (18, 17):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                self.publish(b'stale', stale)
            error = caught.exception.stderr.decode()
            self.assertIn(f'refusing to publish versionCode {stale}', error)
            self.assertIn('already has versionCode 18', error)
        async with self.http.get(url + 'version') as response:
            self.assertEqual((await response.json())['versionCode'], 18)
        self.publish(b'forced', 17, force=True)
        async with self.http.get(url + 'version') as response:
            self.assertEqual((await response.json())['versionCode'], 17)

    async def test_chart_projection(self):
        state = self.app['service']
        frame = dict(now=123.99, tau_seconds=3, decoding=True, prefilling=False,
                     decode_reading=42.25, prefill_reading=88,
                     instances={'private': {'at': 123.99, 'tokens': 60}},
                     prefill={'private': {'at': 123.99, 'tokens': 120}})

        async def stream(request):
            self.assertEqual(request.headers['Authorization'], 'Bearer ' + state['runtime_token'])
            return web.Response(text='event: activity\ndata: {}\n\ndata: ' + json.dumps(frame) + '\n\n',
                                content_type='text/event-stream')

        upstream = web.Application()
        upstream.router.add_get('/telemetry/stream', stream)
        server = TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        path = '/dashboard/chat/metrics'
        gauges = dict(gpu_busy_percent=21.0, gpu_temp_c=None, gpu_power_w=10.5, gpu_clock_mhz=None,
                      ram_used_bytes=2**33, ram_resident_bytes=2**34, ram_total_bytes=2**36,
                      admission_headroom_bytes=-512)
        snapshot = dict(host=dict(gauges, extra='private', gpu_temp_c='invalid'),
                        memory=dict(available=True, headroom_bytes=-512, models=['private']))
        with patch.dict(state['config'], scheduler_url=str(server.make_url('/'))), \
                patch.object(service.dashboard.telemetry, 'snapshot', return_value=snapshot):
            self.assertEqual(await self.get(path), dict(window_seconds=120, bucket_seconds=1,
                samples=[dict(at=123, decode_tps=20, prefill_tps=40)], gauges=gauges))
            frame.update(decoding=False, prefilling=True)
            del frame['prefill_reading']
            self.assertEqual((await self.get(path))['samples'], [dict(at=123, decode_tps=20, prefill_tps=40)])
            frame.clear()
            self.assertEqual((await self.get(path))['samples'], [])
            await server.close()
            snapshot.update(host={}, memory={'available': False})
            self.assertEqual(await self.get(path), dict(window_seconds=120, bucket_seconds=1,
                                                         samples=[], gauges=dict.fromkeys(gauges)))

    async def test_preview_is_chat_only(self):
        state = self.app['service']
        state['config']['chat_preview'] = {'host': 'host.example', 'login': 'owner@example.org'}
        app = web.Application()
        app['service'] = state
        app.router.add_route('*', '/{path:.*}', service.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        headers = {'Tailscale-User-Login': 'owner@example.org', 'X-Forwarded-Host': 'host.example',
                   'X-Forwarded-Proto': 'https'}
        path = '/dashboard/chat'
        async with self.http.get(self.url + path, headers=headers) as response:
            self.assertEqual(response.status, 401)
        with tempfile.TemporaryDirectory(dir='.') as directory:
            sock = Path(directory).name + '/chat.sock'
            await web.UnixSite(runner, sock).start()
            async with ClientSession('http://localhost', connector=UnixConnector(path=sock)) as client:
                self.assertEqual((await client.get(path, headers=headers)).status, 403)
                folder = state['root'] / 'hub-app'
                folder.mkdir()
                (folder / 'app-debug.apk').write_bytes(b'apk')
                (folder / 'version.json').write_text('{"size":3}')
                updates = ('/app/version', '/app/download', '/paired')
                headers['X-Hub-Channel'] = 'session'
                for suffix in updates:
                    self.assertEqual((await client.get(path + suffix, headers=headers)).status, 403)
                with patch.object(chat, 'tailscaled_peer', return_value=True):
                    for route in ('/', '/dashboard', '/dashboard/data', '/dashboard/metrics', '/health', '/identities'):
                        self.assertEqual((await client.get(route, headers=headers)).status, 404)
                    for change in ({'Tailscale-User-Login': 'other@example.org'}, {'X-Forwarded-Proto': 'http'},
                                   {'X-Forwarded-Host': 'wrong'}, {'Tailscale-Funnel-Request': '?1'}):
                        for suffix in ('', *updates):
                            self.assertEqual((await client.get(path + suffix, headers=headers | change)).status, 403)
                    for suffix in ('', '/agents', *updates, *('/' + name for name in chat.ASSETS)):
                        self.assertEqual((await client.get(path + suffix, headers=headers)).status, 200)
                    route = path + '/metrics'
                    with patch.object(service.dashboard, 'chat_metrics', return_value={'samples': []}) as metrics:
                        response = await client.get(route, headers=headers)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                        self.assertEqual(await response.json(), {'samples': []})
                        self.assertEqual((await client.get(route, headers=headers | {
                            'Tailscale-User-Login': 'other'})).status, 403)
                        for origin, status in [('https://wrong', 403), ('https://host.example', 404)]:
                            result = await client.post(route, headers=headers | {'Origin': origin})
                            self.assertEqual(result.status, status)
                        metrics.assert_awaited_once()
                    timer = dict(id='daily', label='Daily', next_due=123)
                    agent = dict(id='planner', actual_phase='idle', desired_phase='running')
                    view = dict(can_control=True, identities=[dict(agent, station_grants=['private'])],
                                schedules=[dict(timer, enabled=True, finished=False, extra='private'),
                                           dict(timer, enabled=False), dict(timer, enabled=True, finished=True)])
                    with patch.object(service.dashboard, 'snapshot', return_value=view):
                        response = await client.get(path + '/overview', headers=headers)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                        self.assertEqual(await response.json(), {'identities': [agent], 'schedules': [timer]})
                        denied = await client.get(path + '/overview', headers=headers | {'Tailscale-User-Login': 'other'})
                        self.assertEqual(denied.status, 403)
                    with self.subTest('preview stream'):
                        route = path + '/stream?to=planner'
                        self.assertEqual((await client.get(route, headers=headers | {
                            'Tailscale-User-Login': 'other@example.org'})).status, 403)
                        async with client.get(route, headers=headers) as stream:
                            self.assertTrue((await self.frame(stream))['reset'])
                    body = {'id': 'preview-test', 'to': 'planner', 'text': 'Test'}
                    for origin, status in [('https://wrong', 403), ('https://host.example', 200)]:
                        result = await client.post(path + '/messages', headers=headers | {'Origin': origin}, json=body)
                        self.assertEqual(result.status, status)

    async def frame(self, stream):
        self.assertEqual(stream.content_type, 'text/event-stream')
        self.assertEqual(stream.headers['Cache-Control'], 'no-store')
        line = await asyncio.wait_for(stream.content.readuntil(b'\n\n'), 2)
        return json.loads(line.removeprefix(b'data: '))

    async def test_paired_inbox_pages_only_incoming_chat(self):
        state = self.app['service']
        root = state['root']
        baseline = chat.inbox(root, 0, 0)['cursor']
        async with self.http.get(self.url + '/dashboard/chat/inbox?after=0', headers=self.headers) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual((await result.json())['messages'], [])
        await self.post('/tools/send_message', {'to': 'librarian', 'text': 'peer'}, self.actor_headers('planner'))
        await self.post('/tools/send_message', {'to': 'user', 'text': 'direct'}, self.actor_headers('planner'))
        with storage.transaction(root) as db:
            storage.put(db, 'streams', chat.STREAM, {'id': chat.STREAM})
            for i in range(101):
                service.publish_tx(db, chat.STREAM, 'message.sent',
                                   {'to': chat.ADDRESS, 'text': str(i)}, 'librarian', f'inbox-{i}')
        request = SimpleNamespace(method='GET', query={'after': str(baseline)})
        page = json.loads((await service._chat(request, state, ['dashboard', 'chat', 'inbox'], {}, paired=True)).body)
        self.assertEqual([row['text'] for row in page['messages']], ['direct', *map(str, range(99))])
        self.assertEqual(page['messages'][0]['agent'], 'planner')
        tail = chat.inbox(root, page['cursor'], 0)
        self.assertEqual([row['text'] for row in tail['messages']], ['99', '100'])
        self.assertEqual(chat.inbox(root, tail['cursor'], 0)['messages'], [])
        self.assertEqual(chat.inbox(root, 0, tail['messages'][-1]['at'] + 1)['messages'], [])

    async def test_live_unified_thread_and_reconnect(self):
        state = self.app['service']
        with storage.transaction(state['root']) as db:
            storage.put(db, 'subscriptions', 'planner.telegram', {
                'id': 'planner.telegram', 'stream': 'files', 'target': 'planner'})
        url = self.url + '/dashboard/chat/stream?to=planner'
        async with self.http.get(url, headers=self.headers) as live:
            self.assertEqual((await self.frame(live))['messages'], [])
            job = await self.spawn()
            roster = (await self.frame(live))['agents']
            child = next(a for a in roster if a['id'] == job['id'])
            self.assertEqual(child['title'], 'Generated nested job')
            self.assertFalse(child['archived'])
            for route in ('unbound', 'bound'):
                service.publish(state, {'stream': 'files', 'type': 'telegram.message',
                    'payload': {'route': route, 'message': {'message_id': 23, 'text': route}}},
                    'source:fixture')
            incoming, = (await self.frame(live))['messages']
            self.assertTrue(incoming['mine'])
            self.assertFalse(incoming['handled'])
            self.assertEqual(incoming['text'], 'bound')
            self.assertEqual(await self.get('/dashboard/chat/messages?to=librarian'), [])
            await self.post('/tools/reply', {'message_ids': [23], 'text': 'Reply'}, self.actor_headers('planner'))
            reply, = (await self.frame(live))['messages']
            self.assertTrue(reply['to_chat'])
            self.assertFalse(reply['mine'])
            await self.post('/dashboard/chat/messages', {'id': 'web', 'to': 'planner', 'text': 'Web'},
                            {'Origin': self.url, **self.headers})
            web_message, = (await self.frame(live))['messages']
            self.assertEqual(web_message['publisher'], incoming['publisher'])
            self.assertFalse(web_message['handled'])
            handled_incoming = {**incoming, 'handled': True}
            history = '/dashboard/chat/messages?to=planner&before='
            self.assertEqual(await self.get(history + str(reply['seq'])), [handled_incoming])
            self.assertEqual(await self.get(history + str(incoming['seq'])), [])
        async with self.http.get(url, headers=self.headers) as resumed:
            snapshot = await self.frame(resumed)
            self.assertTrue(snapshot['reset'])
            self.assertEqual(snapshot['messages'], [handled_incoming, reply, web_message])
            await self.post('/tools/complete_job', {'result': 'Done'}, self.child_headers(job))
            await self.post('/tick', {})
            roster = (await self.frame(resumed))['agents']
            self.assertTrue(next(a for a in roster if a['id'] == job['id'])['archived'])

    async def test_atomic_chat_reply(self):
        self.app["service"]["config"]["dashboard_local_controls"] = True
        path = '/dashboard/chat/messages'
        origin = {'Origin': self.url}
        headers = self.actor_headers('planner')
        await self.post(path, {'id': 'initial', 'to': 'planner', 'text': 'Hello'}, origin)
        await self.post('/tools/send_message', {'to': chat.ADDRESS, 'text': 'Which\noption?'}, headers)
        original = (await self.get(path + '?to=planner'))[-1]
        body = {'id': 'answer', 'to': 'planner', 'text': 'Second', 'reply_to': original['id']}
        sent = await self.post(path, body, origin)
        self.assertEqual(sent, await self.post(path, body, origin))
        await self.post(path, dict(body, id='wrong-thread', to='librarian'), origin, status=400)
        await self.post(path, dict(body, reply_to=None), origin, status=400)
        inbox = await self.post('/tools/inbox', {}, headers)
        event = next(e for e in inbox if e['id'] == sent['id'])
        self.assertEqual(event['payload']['text'], 'Second')
        self.assertEqual(event['payload']['reply_to'], original['id'])
        self.assertIn('Which option?', context.brief(event, 'fixture'))
        answer, = await self.get(path + '?to=planner&after=' + str(original['seq']))
        self.assertEqual(answer['reply_to'], original['id'])
        self.assertEqual(answer['reply_preview'], {'publisher': 'planner', 'snippet': 'Which option?'})
        self.assertEqual(answer['text'], 'Second')

    async def test_reply_preview_image_attachment_across_history_pages(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        path = '/dashboard/chat/'
        origin = {'Origin': self.url}
        png = Path(service.__file__).with_name('chat-512.png').read_bytes()
        async with self.http.post(self.url + path + 'attachments?name=icon.png', data=png,
                                  headers={**origin, 'Content-Type': 'image/png'}) as response:
            file = await response.json()
        await self.post(path + 'messages', {'id': 'icon', 'to': 'planner', 'text': 'Icon: ' + file['url']}, origin)
        original, = await self.get(path + 'messages?to=planner')
        self.assertEqual(original['attachments'], [file])
        receipt = await self.post(path + 'messages', {'id': 'answer', 'to': 'planner', 'text': 'Looks good!',
                                                      'reply_to': original['id']}, origin)
        reply, = await self.get(path + f"messages?to=planner&after={original['seq']}")
        self.assertEqual(reply['id'], receipt['id'])
        self.assertEqual(reply['reply_preview']['attachments'], [file])
        with storage.transaction(state['root']) as db:
            for i in range(99):
                service.publish_tx(db, 'user.messages', 'message.sent',
                                   {'to': 'user', 'text': f'filler-{i}'}, 'planner', f'filler-{i}')
        page = await self.get(path + 'messages?to=planner')
        self.assertNotIn(original['id'], [m['id'] for m in page])
        outside, = [m for m in page if m['id'] == receipt['id']]
        self.assertEqual(outside['reply_preview']['attachments'], [file])

    async def test_tree_and_bidirectional_chat(self):
        first = await self.spawn()
        second = await self.spawn(first, 'second')
        rows = await self.get('/dashboard/chat/agents')
        parents = {row['id']: row['parent'] for row in rows}
        self.assertIsNone(parents['librarian'])
        self.assertEqual(parents[first['id']], 'librarian')
        self.assertEqual(parents[second['id']], first['id'])
        self.assertNotIn('options', rows[-1])
        self.app['service']['config']['dashboard_local_controls'] = True
        for address, headers in [('planner', self.actor_headers('planner')), (second['id'], self.child_headers(second))]:
            path = '/dashboard/chat/messages'
            body = {'id': 'chat-' + address, 'text': 'Hello ' + address, 'to': address}
            origin = {'Origin': self.url}
            sent = await self.post(path, body, origin)
            self.assertEqual(sent, await self.post(path, body, origin))
            await self.post(path, dict(body, text='different'), origin, status=400)
            inbox = await self.post('/tools/inbox', {}, headers)
            self.assertEqual([e['id'] for e in inbox], [sent['id']])
            self.assertEqual(inbox[0]['publisher'], chat.ADDRESS)
            self.assertIn('send_message(to="mailbox:dashboard-chat"', context.brief(inbox[0], 'fixture'))
            await self.post('/tools/send_message', {'to': chat.ADDRESS, 'text': 'Hi', 'reply_to': sent['id']}, headers)
            history = await self.get(path + '?to=' + address)
            self.assertEqual([row['text'] for row in history], [body['text'], 'Hi'])
            self.assertEqual([row['mine'] for row in history], [True, False])
            self.assertEqual(await self.get(path + '?to=' + address + '&after=' + str(history[0]['seq'])), history[1:])
        self.assertEqual(await self.get('/dashboard/chat/messages?to=librarian'), [])
        self.assertEqual(await self.get('/events?stream=user.messages'), [])
        await self.post(path, dict(body, to='missing'), origin, status=400)
        await self.post(path, dict(body, text='   '), origin, status=400)

    async def test_retry_and_thread_across_job_replacement(self):
        first = await self.spawn()
        old = first['id']
        self.app['service']['config']['dashboard_local_controls'] = True
        path = '/dashboard/chat/messages'
        origin = {'Origin': self.url}
        async with self.http.post(self.url + '/dashboard/chat/attachments?name=note.pdf&to=' + old,
                                  headers=origin, data=b'%PDF-1.4\nfixture') as response:
            staged = await response.json()
        body = {'to': old, 'text': 'Before replacement', 'id': 'original', 'attachments': [{'id': staged['id']}]}
        receipt = await self.post(path, body, origin)
        await self.post('/tools/complete_job', {'result': 'Done'}, self.child_headers(first))
        await self.post('/tick', {})
        self.transcripts[old] = {'format': 'opencode.projected.v1', 'data': {'info': {'id': 'ses_demo'},
            'messages': [{'id': 'msg_1', 'type': 'user', 'text': 'Original task'}]}}
        revived = await self.post('/tools/revive_ephemeral', {'id': old, 'operation': 'again'},
                                  self.actor_headers('librarian'))
        self.assertNotEqual(old, revived['id'])
        self.assertEqual(receipt, await self.post(path, body, origin))
        self.assertEqual(receipt, await self.post(path, dict(body, to=revived['id']), origin))
        await self.post(path, dict(body, text='After replacement', id='next', attachments=[]), origin)
        destination = self.work / 'retrieved.pdf'
        await self.post('/tools/read_attachment', dict(id=staged['id'], event_id=receipt['id'],
                                                       destination=str(destination)), self.child_headers(revived))
        self.assertEqual(destination.read_bytes(), b'%PDF-1.4\nfixture')
        messages = await self.get(path + '?to=' + old)
        self.assertEqual([row['recipient'] for row in messages], [old, revived['id']])
        self.assertEqual(await self.get(path + "?to=" + revived["id"]), messages)
        self.assertEqual(await self.get(path + f"?to={revived['id']}&before={messages[1]['seq']}"), messages[:1])
        async with self.http.get(self.url + "/dashboard/chat/stream?to=" + old) as live:
            self.assertEqual((await self.frame(live))["messages"], messages)
        agents = await self.get('/dashboard/chat/agents')
        self.assertEqual([a['id'] for a in agents if a['parent'] == 'librarian'], [old])

    async def test_history_before(self):
        state = self.app['service']
        path = '/dashboard/chat/messages?to=planner'
        async with self.http.get(self.url + path + '&before=100') as response:
            self.assertEqual(response.status, 401)
        with storage.transaction(state['root']) as db:
            for i in range(205):
                for sender in ('planner', 'librarian'):
                    service.publish_tx(db, 'user.messages', 'message.sent',
                                       {'to': 'user', 'text': f'{sender}-{i}'}, sender, f'{sender}-{i}')
        newest = await self.get(path)
        middle = await self.get(path + '&before=' + str(newest[0]['seq']))
        first = await self.get(path + '&before=' + str(middle[0]['seq']))
        self.assertEqual(list(map(len, (first, middle, newest))), [5, 100, 100])
        self.assertEqual([m['text'] for m in first + middle + newest], [f'planner-{i}' for i in range(205)])
        self.assertEqual(await self.get(path + '&before=' + str(first[0]['seq'])), [])
        self.assertEqual(await self.get(path + f"&after={first[2]['seq']}&before={middle[0]['seq']}"), first[3:])
        async with self.http.get(self.url + path + '&before=invalid', headers=self.headers) as response:
            self.assertEqual(response.status, 400)

    @pytest.mark.slow  # 18 real concurrent HTTP sends serialize on the SQLite write lock; busy-handler backoff costs ~0.15s.
    async def test_concurrent_sends_and_offline_retry(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        path = '/dashboard/chat/messages'
        origin = {'Origin': self.url}
        body = dict(to='planner', id='lost-response', text='Did this arrive?')
        # Disconnect after acceptance, before consuming the JSON receipt.
        async with ClientSession() as client:
            async with client.post(self.url + path, json=body, headers=origin) as response:
                self.assertEqual(response.status, 200)
        first, = await self.get(path + '?to=planner')
        sends = [dict(body, id=f'{tab}-{i}', text=f'{tab}/{i}') for i in range(8) for tab in 'ab']
        receipts = await asyncio.gather(*(self.post(path, item, origin) for item in [body, *sends, body]))
        self.assertEqual(receipts[0], receipts[-1])
        self.assertEqual(receipts[0]['id'], first['id'])
        history = await self.get(path + '?to=planner')
        self.assertEqual(history[0], first)
        self.assertCountEqual([m['id'] for m in history], [r['id'] for r in receipts[:-1]])
        self.assertCountEqual([m['text'] for m in history[1:]], [s['text'] for s in sends])
        for cursor in (first, history[8]):
            self.assertEqual(await self.get(path + '?to=planner&after=' + str(cursor['seq'])),
                             history[history.index(cursor) + 1:])

    async def test_archive_and_expiry_on_open_feed(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        job = await self.spawn()
        address = job['id']
        path = '/dashboard/chat/messages'
        body = dict(to=address, id='retained', text='Still readable until expiry')
        receipt = await self.post(path, body, {'Origin': self.url})
        await self.post('/tools/complete_job', {'result': 'Finished'}, self.child_headers(job))
        await self.post('/tick', {})
        history = await self.get(path + '?to=' + address)
        self.assertEqual([m['id'] for m in history], [receipt['id']])
        url = self.url + '/dashboard/chat/stream?to=' + address
        async with self.http.get(url) as live:
            snapshot = await self.frame(live)
            self.assertEqual(snapshot['messages'], history)
            self.assertTrue(next(a for a in snapshot['agents'] if a['id'] == address)['archived'])
            await expire_job(state)
            async with self.http.get(self.url + path + '?to=' + address) as missing:
                self.assertEqual(missing.status, 400)
                self.assertNotIn(body['text'], await missing.text())
            await self.post(path, body, {'Origin': self.url}, status=400)
            self.assertNotIn(address, [a['id'] for a in await self.get('/dashboard/chat/agents')])
            self.assertEqual(await asyncio.wait_for(live.content.readline(), 2), b'event: removed\n')
        async with self.http.get(url) as reconnect:
            self.assertEqual(await reconnect.content.readline(), b'event: removed\n')
        # Force expiry between the roster snapshot and the history query.
        with patch.object(chat, "agents", side_effect=[snapshot["agents"], chat.agents(state["root"])]):
            async with self.http.get(url) as raced:
                self.assertEqual(await raced.content.readline(), b"event: removed\n")

    async def test_dictate_loopback_auth_and_local_asr(self):
        import wave
        from cointos import local_asr

        self.assertNotIn('telegram_voice', Path(chat.__file__).read_text())
        async with self.http.post(self.url + '/dashboard/chat/dictate', json={}) as response:
            self.assertEqual(response.status, 401)
        self.app['service']['config']['dashboard_local_controls'] = True
        async with self.http.post(self.url + '/dashboard/chat/dictate', json={},
                                  headers={'Origin': 'https://elsewhere.invalid'}) as response:
            self.assertEqual(response.status, 403)

        app = web.Application()

        async def handle_dictate(request):
            chat.restrict(request)
            return await chat.dictate(request)

        app.router.add_post('/dashboard/chat/dictate', handle_dictate)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        base = str(server.make_url('/')).rstrip('/')
        url = base + '/dashboard/chat/dictate'
        pcm = b'\x01\x00\x02\x00' * 160
        seen = {}

        def fake_transcribe(path, timeout=120):
            seen['timeout'] = timeout
            with wave.open(str(path), 'rb') as wav:
                seen['params'] = (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
                seen['frames'] = wav.readframes(wav.getnframes())
            return {'status': 'ok', 'text': 'hello loopback'}

        with patch.object(local_asr, 'transcribe_audio', side_effect=fake_transcribe) as mock_asr:
            async with self.http.post(url, data=pcm, headers={
                    'Origin': 'https://wrong.invalid', 'Content-Type': 'audio/pcm'}) as response:
                self.assertEqual(response.status, 403)
            async with self.http.post(url, data=pcm, headers={
                    'Origin': base, 'Content-Type': 'text/plain'}) as response:
                self.assertEqual(response.status, 415)
            async with self.http.post(url, data=b'\x01', headers={
                    'Origin': base, 'Content-Type': 'audio/pcm'}) as response:
                self.assertEqual(response.status, 400)
            async with self.http.post(url, data=pcm, headers={
                    'Origin': base, 'Content-Type': 'audio/pcm'}) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertEqual(await response.json(), {'text': 'hello loopback'})
            mock_asr.assert_called_once()
        self.assertEqual(seen, {'timeout': 120, 'params': (1, 2, 16000), 'frames': pcm})

        with patch.object(local_asr, 'transcribe_audio', return_value={'status': 'failed', 'error': 'offline'}):
            async with self.http.post(url, data=pcm, headers={
                    'Origin': base, 'Content-Type': 'audio/pcm'}) as response:
                self.assertEqual(response.status, 503)

    async def test_projected_telegram_reply_metadata_and_attachments(self):
        state = self.app['service']
        with storage.transaction(state['root']) as db:
            storage.put(db, 'subscriptions', 'planner.telegram', {
                'id': 'planner.telegram', 'stream': 'files', 'target': 'planner'})

        photo_event = service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'staged_attachments': [{'kind': 'photo', 'path': '/tmp/staged/photo.jpg'}],
                'message': {
                    'message_id': 101,
                    'caption': 'Look at this',
                    'photo': [
                        {'file_id': 'small-photo', 'file_unique_id': 'u-small', 'width': 90, 'height': 90, 'file_size': 1000},
                        {'file_id': 'large-photo', 'file_unique_id': 'u-large', 'width': 1280, 'height': 720, 'file_size': 54321},
                    ],
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'message': {
                    'message_id': 102,
                    'document': {
                        'file_id': 'doc-1', 'file_unique_id': 'u-doc',
                        'file_name': 'report.pdf', 'mime_type': 'application/pdf', 'file_size': 4096,
                    },
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'voice_transcription': {'status': 'ok', 'text': 'voice note text', 'path': '/tmp/staged/voice.ogg'},
                'message': {
                    'message_id': 103,
                    'voice': {'file_id': 'voice-1', 'file_unique_id': 'u-voice', 'duration': 9, 'mime_type': 'audio/ogg', 'file_size': 8192},
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'message': {
                    'message_id': 104,
                    'audio': {
                        'file_id': 'audio-1', 'file_unique_id': 'u-audio', 'duration': 185,
                        'file_name': 'track.mp3', 'title': 'Track', 'performer': 'Artist',
                        'mime_type': 'audio/mpeg', 'file_size': 1048576,
                    },
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'message': {
                    'message_id': 105,
                    'video': {
                        'file_id': 'vid-1', 'file_unique_id': 'u-vid', 'width': 1920, 'height': 1080,
                        'duration': 30, 'file_name': 'clip.mp4', 'mime_type': 'video/mp4', 'file_size': 2097152,
                    },
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'message': {
                    'message_id': 106,
                    'text': 'Replying to my photo',
                    'reply_to_message': {'message_id': 101, 'caption': 'Look at this'},
                },
            },
        }, 'source:fixture')

        service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {
                'route': 'bound',
                'message': {
                    'message_id': 107,
                    'text': 'Option A',
                    'quote': {'text': 'Which option?'},
                    'reply_to_message': {
                        'message_id': 999,
                        'from': {'id': 77, 'is_bot': True},
                        'text': 'Which option? A or B?',
                    },
                },
            },
        }, 'source:fixture')

        rows = await self.get('/dashboard/chat/messages?to=planner')
        self.assertEqual(len(rows), 7)
        photo_row, doc_row, voice_row, audio_row, video_row, reply_inbound, reply_bot = rows

        self.assertEqual(photo_row['attachments'], [{
            'kind': 'photo', 'source': 'telegram', 'name': 'photo.jpg', 'mime': 'image/jpeg',
            'file_id': 'large-photo', 'file_unique_id': 'u-large', 'size': 54321,
            'width': 1280, 'height': 720, 'staged_path': '/tmp/staged/photo.jpg',
        }])
        self.assertEqual(doc_row['attachments'], [{
            'kind': 'document', 'source': 'telegram', 'name': 'report.pdf', 'mime': 'application/pdf',
            'file_id': 'doc-1', 'file_unique_id': 'u-doc', 'size': 4096,
        }])
        self.assertEqual(voice_row['attachments'], [{
            'kind': 'voice', 'source': 'telegram', 'name': 'voice.ogg', 'mime': 'audio/ogg',
            'file_id': 'voice-1', 'file_unique_id': 'u-voice', 'size': 8192, 'duration': 9,
            'staged_path': '/tmp/staged/voice.ogg', 'transcription': 'voice note text',
        }])
        self.assertEqual(audio_row['attachments'], [{
            'kind': 'audio', 'source': 'telegram', 'name': 'track.mp3', 'mime': 'audio/mpeg',
            'file_id': 'audio-1', 'file_unique_id': 'u-audio', 'size': 1048576, 'duration': 185,
            'title': 'Track', 'performer': 'Artist',
        }])
        self.assertEqual(video_row['attachments'], [{
            'kind': 'video', 'source': 'telegram', 'name': 'clip.mp4', 'mime': 'video/mp4',
            'file_id': 'vid-1', 'file_unique_id': 'u-vid', 'size': 2097152,
            'duration': 30, 'width': 1920, 'height': 1080,
        }])

        self.assertEqual(reply_inbound['reply_to'], photo_event['id'])
        self.assertEqual(reply_inbound['reply_preview'], {
            'publisher': chat.ADDRESS,
            'snippet': 'Look at this',
            'attachments': photo_row['attachments'],
        })
        self.assertEqual(reply_bot['reply_to'], 'telegram:999')
        self.assertEqual(reply_bot['reply_preview'], {
            'publisher': 'planner',
            'snippet': 'Which option?',
        })

    async def test_history_handled_flags_for_telegram_and_mailbox(self):
        state = self.app['service']
        state['config']['dashboard_local_controls'] = True
        with storage.transaction(state['root']) as db:
            storage.put(db, 'subscriptions', 'planner.telegram', {
                'id': 'planner.telegram', 'stream': 'files', 'target': 'planner'})

        tg_event = service.publish(state, {
            'stream': 'files', 'type': 'telegram.message',
            'payload': {'route': 'bound', 'message': {'message_id': 55, 'text': 'From Telegram'}},
        }, 'source:fixture')
        hub_receipt = await self.post('/dashboard/chat/messages', {
            'id': 'hub-1', 'to': 'planner', 'text': 'From Hub',
        }, {'Origin': self.url})

        rows = {row['id']: row for row in await self.get('/dashboard/chat/messages?to=planner')}
        self.assertIs(rows[tg_event['id']]['handled'], False)
        self.assertIs(rows[hub_receipt['id']]['handled'], False)

        tg_reply = await self.post('/tools/reply', {'message_ids': [55], 'text': 'Got Telegram'},
                                   self.actor_headers('planner'))
        rows = {row['id']: row for row in await self.get('/dashboard/chat/messages?to=planner')}
        self.assertIs(rows[tg_event['id']]['handled'], True)
        self.assertIs(rows[hub_receipt['id']]['handled'], False)
        self.assertNotIn('handled', rows[tg_reply['id']])

        hub_reply = await self.post('/tools/reply', {'message_ids': [hub_receipt['id']], 'text': 'Got Hub'},
                                    self.actor_headers('planner'))
        rows = {row['id']: row for row in await self.get('/dashboard/chat/messages?to=planner')}
        self.assertIs(rows[tg_event['id']]['handled'], True)
        self.assertIs(rows[hub_receipt['id']]['handled'], True)
        self.assertNotIn('handled', rows[hub_reply['id']])

    async def test_dashboard_chat_excludes_inter_agent_parent_child_messages(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        with storage.transaction(self.app['service']['root']) as db:
            storage.put(db, 'ephemera', 'event_worker_1', {
                'id': 'event_worker_1', 'name': 'Worker', 'parent': 'planner',
                'state': 'active', 'station': 'st', 'created_at': 100.0,
            })
        origin = {'Origin': self.url}
        # Real user <-> planner conversation on mailbox:dashboard-chat
        await self.post('/dashboard/chat/messages', {'id': 'u1', 'to': 'planner', 'text': 'User message'}, origin)
        await self.post('/tools/send_message', {'to': chat.ADDRESS, 'text': 'Agent reply to user'}, self.actor_headers('planner'))
        # Inter-agent chatter between parent ('planner') and ephemeral child ('event_worker_1')
        service.publish(self.app['service'], {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'event_worker_1', 'text': 'Internal dispatch to child'},
        }, 'planner')
        service.publish(self.app['service'], {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'planner', 'text': 'Internal receipt from child'},
        }, 'event_worker_1')

        # Dashboard chat history for planner must show ONLY user <-> planner messages.
        rows = await self.get('/dashboard/chat/messages?to=planner')
        texts = [row['text'] for row in rows]
        self.assertEqual(texts, ['User message', 'Agent reply to user'])
        self.assertNotIn('Internal dispatch to child', texts)
        self.assertNotIn('Internal receipt from child', texts)

        # Dashboard chat SSE stream must also exclude inter-agent messages.
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(self.url + '/dashboard/chat/stream?to=planner') as resp:
                self.assertEqual(resp.status, 200)
                frame = None
                async for raw in resp.content:
                    if raw.startswith(b'data: '):
                        frame = json.loads(raw[6:])
                        break
        self.assertIsNotNone(frame)
        self.assertEqual([m['text'] for m in frame['messages']], ['User message', 'Agent reply to user'])

    async def test_ephemeral_cannot_post_unsolicited_to_dashboard_chat(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        child = await self.spawn(None, 'Background task')
        # Unsolicited send_message from ephemeral child to mailbox:dashboard-chat is refused.
        resp = await self.post(
            '/tools/send_message',
            {'to': chat.ADDRESS, 'text': 'Unsolicited worker ping'},
            self.child_headers(child),
            status=400,
        )
        self.assertIn('cannot send_message to "mailbox:dashboard-chat"', resp.get('error', ''))
        self.assertEqual(await self.get('/dashboard/chat/messages?to=' + child['id']), [])

        # Once the user messages the child directly on dashboard-chat, the child may reply there.
        sent = await self.post(
            '/dashboard/chat/messages',
            {'id': 'direct-u1', 'to': child['id'], 'text': 'Hey worker'},
            {'Origin': self.url},
        )
        reply = await self.post(
            '/tools/send_message',
            {'to': chat.ADDRESS, 'text': 'Direct reply', 'reply_to': sent['id']},
            self.child_headers(child),
        )
        self.assertTrue(reply['accepted'])

    async def test_hub_parity_audio_asr_attachment_routing_and_user_send(self):
        from cointos import chat_media, local_asr
        self.app['service']['config']['dashboard_local_controls'] = True
        origin = {'Origin': self.url}
        headers = self.actor_headers('planner')

        # 1. Audio MIME detection from magic bytes
        self.assertEqual(chat_media.mime(b'OggS\x00\x02\x00\x00\x00\x00\x00\x00'), 'audio/ogg')
        self.assertEqual(chat_media.mime(b'RIFF\x24\x00\x00\x00WAVE'), 'audio/wav')
        self.assertEqual(chat_media.mime(b'fLaC\x00\x00\x00\x22\x00\x00\x00\x00'), 'audio/flac')
        self.assertEqual(chat_media.mime(b'ID3\x03\x00\x00\x00\x00\x00\x00\x00\x00'), 'audio/mpeg')

        # 2. Register a standing captionless attachment route for planner
        route_dest = self.work / 'routed-audio'
        self.instances[service.execution(self.app['service'], 'identity:planner')]['station']['filesystem_roots'] = [str(self.work)]
        await self.post(
            '/tools/attachment_route',
            {'id': 'voice-drop', 'destination': str(route_dest), 'kinds': ['audio'], 'captionless_only': True},
            headers,
        )

        # 3. Upload a captionless OGG voice note via Hub and verify auto-ASR + attachment_route copy
        ogg_bytes = b'OggS\x00\x02\x00\x00\x00\x00\x00\x00fake-voice-payload'
        async with self.http.post(
            self.url + '/dashboard/chat/attachments?name=note.ogg&to=planner',
            data=ogg_bytes,
            headers={**origin, 'Content-Type': 'application/octet-stream'},
        ) as resp:
            self.assertEqual(resp.status, 200)
            uploaded = await resp.json()
        self.assertEqual(uploaded['mime'], 'audio/ogg')

        with patch.object(local_asr, 'transcribe_audio', return_value={'status': 'ok', 'text': 'Check the server status'}):
            sent = await self.post(
                '/dashboard/chat/messages',
                {'id': 'voice-1', 'to': 'planner', 'text': '', 'attachments': [{'id': uploaded['id']}]},
                origin,
            )

        # Verify brief renders the local ASR transcription
        inbox = await self.post('/tools/inbox', {}, headers)
        ev = next(e for e in inbox if e['id'] == sent['id'])
        rendered = context.brief(ev, 'fixture')
        self.assertIn('Transcription: Check the server status', rendered)

        # Verify captionless attachment was auto-routed to route_dest
        routed_files = list(route_dest.glob('*note.ogg'))
        self.assertEqual(len(routed_files), 1)
        self.assertEqual(routed_files[0].read_bytes(), ogg_bytes)

        # 4. send_message(to="user", reply_to=...) marks the Hub message handled
        reply = await self.post(
            '/tools/send_message',
            {'to': 'user', 'text': 'Server is green', 'reply_to': sent['id']},
            headers,
        )
        self.assertTrue(reply['accepted'])
        rows = {r['id']: r for r in await self.get('/dashboard/chat/messages?to=planner')}
        self.assertIs(rows[sent['id']]['handled'], True)

        # 5. send_message(to="user", attachments=[...]) delivers via Hub
        out_file = self.work / 'report.png'
        out_file.write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 16)
        att_send = await self.post(
            '/tools/send_message',
            {'to': 'user', 'text': 'Chart attached', 'attachments': [{'path': str(out_file)}]},
            headers,
        )
        self.assertEqual(att_send['delivery'], 'delivered')
        self.assertEqual(att_send['stream'], chat.STREAM)

    async def test_raise_alarm_publishes_to_inbox_and_blocks_ephemera(self):
        self.app['service']['config']['dashboard_local_controls'] = True
        headers = self.actor_headers('planner')
        # Empty message rejected
        await self.post('/tools/raise_alarm', {'message': '   '}, headers, status=400)
        # Ephemeral child rejected
        child = await self.spawn(None, 'Worker')
        await self.post('/tools/raise_alarm', {'message': 'Fire!'}, self.child_headers(child), status=400)
        # Persistent identity succeeds and surfaces alarm=1 in chat.inbox()
        res = await self.post('/tools/raise_alarm', {'title': 'Server Down', 'message': 'Disk full on halomit'}, headers)
        self.assertTrue(res['ok'])
        self.assertTrue(res['alarm'])
        self.assertEqual(res['delivery'], 'delivered')
        self.assertEqual(res['stream'], chat.STREAM)
        inbox = chat.inbox(self.app['service']['root'], 0, 0)
        alarm_rows = [m for m in inbox['messages'] if m.get('alarm')]
        self.assertEqual(len(alarm_rows), 1)
        self.assertEqual(alarm_rows[0]['alarm_title'], 'Server Down')
        self.assertIn('Disk full on halomit', alarm_rows[0]['text'])

    async def test_loopback_rates_status_gauges_and_transcript(self):
        from cointos import dashboard, hub_settings

        state = self.app['service']
        for path in ('/dashboard/chat/rates', '/dashboard/chat/status?to=planner',
                     '/dashboard/chat/gauges', '/dashboard/chat/transcript?to=planner'):
            async with self.http.get(self.url + path) as response:
                self.assertEqual(response.status, 401, path)

        state['config']['dashboard_local_controls'] = True

        # /dashboard/chat/rates streams SSE frames with text/event-stream
        async def fake_chart_frames(_service):
            yield b': keepalive\n\n'
            yield b'data: {"at": 1700000000, "decode_tps": 42.5, "prefill_tps": 1200.0}\n\n'

        with patch.object(dashboard, 'chart_frames', side_effect=fake_chart_frames):
            async with self.http.get(self.url + '/dashboard/chat/rates') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.content_type, 'text/event-stream')
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                body = await response.text()
        self.assertIn(': keepalive\n\n', body)
        self.assertIn('"decode_tps": 42.5', body)
        self.assertIn('"prefill_tps": 1200.0', body)

        # /dashboard/chat/status returns live agent status JSON
        with patch.object(hub_settings, 'status', return_value={'phase': 'decoding', 'active': True}) as mock_status:
            async with self.http.get(self.url + '/dashboard/chat/status?to=planner') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertEqual(await response.json(), {'phase': 'decoding', 'active': True})
            mock_status.assert_awaited_once_with(state, 'planner')

        # /dashboard/chat/gauges returns gauges JSON without rates
        fake_gauges = {
            'window_seconds': 120,
            'bucket_seconds': 1,
            'samples': [],
            'gauges': {'gpu_busy_percent': 65.0, 'ram_used_bytes': 1024},
        }
        with patch.object(dashboard, 'chat_metrics', return_value=fake_gauges) as mock_metrics:
            async with self.http.get(self.url + '/dashboard/chat/gauges') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.json(), fake_gauges)
            mock_metrics.assert_awaited_once_with(state, with_rates=False)

        # /dashboard/chat/transcript returns transcript JSON
        fake_transcript = web.json_response({'turns': [{'role': 'assistant', 'text': 'hi'}], 'has_more': False})
        with patch.object(chat, 'transcript', return_value=fake_transcript) as mock_transcript:
            async with self.http.get(self.url + '/dashboard/chat/transcript?to=planner&full=1') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(await response.json(), {'turns': [{'role': 'assistant', 'text': 'hi'}], 'has_more': False})
            mock_transcript.assert_awaited_once_with(state, service.runtime, 'planner', None, full=True)

        # Un-paired, non-loopback preview calls remain denied (404) for these routes.
        fake_req = SimpleNamespace(method='GET', query={'to': 'planner'})
        for route in ('rates', 'status', 'gauges', 'transcript'):
            with self.assertRaises(web.HTTPNotFound):
                await service._chat(fake_req, state, ['dashboard', 'chat', route], {}, paired=False, loopback=False)


async def expire_job(state):
    # Advance the retention clock without publishing another event to wake SSE.
    import time
    from cointos import expiry

    async def scheduler(service, route, body):
        return {'expiry/recent': [], 'expiry/purge': {'done': True}}[route]

    assert await expiry.prune(state, scheduler, now=time.time() + expiry.seconds(state['config']) + 60) == 1
