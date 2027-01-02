import asyncio
import json
import struct
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cointos import chat, hub_channel as channel, service, storage


def test_operator_routes_require_pairing_and_reuse_existing_controller(tmp_path):
    from types import SimpleNamespace
    from cointos import backend_access, hub_settings
    state = dict(root=storage.initialize(tmp_path), config={})
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'identities', 'reader', dict(id='reader', state='active', backend='desktop',
                    definition={'context': 'secret', 'self_wake': True}))
        backend_access.set_policy(db, 'reader', ['local'])
        for owner in ('reader', 'other'):
            key = 'schedule.' + owner + '.check'
            storage.put(db, 'sources', key, dict(id=key, kind='timer', stream='test', owner=owner, message='secret',
                        enabled=True, cron='47 11 * * 1-5', public_purpose='Check new mail'))

    async def run():
        request = SimpleNamespace(method='GET', query={'to': 'reader'})
        for route in ('settings', 'scheduler'):
            with pytest.raises(web.HTTPNotFound):
                await service._chat(request, state, ['dashboard', 'chat', route], {})
        with patch.object(service, 'runtime', return_value={'desktop': {'location': 'local', 'context': 131072},
                          'alias': {'location': 'local', 'context': 4096},
                          'cloud': {'location': 'hosted', 'provider': 'external'}}):
            info = await hub_settings.settings(state, 'reader')
            assert 'secret' not in str(info)
            assert info['context']['threshold'] == .8
            assert info['connections']['timer'] == 1
            assert info['models'] == []
            assert info['model'] == 'desktop' and info['model_limit'] == 131072
            assert info['wake'] and len(info['schedules']) == 1
            assert info['schedules'][0]['timing'] == 'Weekdays at 11:47am UTC'
            change = dict(action='pause_schedule', id='operation', schedule='schedule.other.check')
            with pytest.raises(web.HTTPBadRequest):
                await hub_settings.apply(state, 'reader', change)
            change['schedule'] = 'schedule.reader.check'
            for action, paused in [('pause_schedule', True), ('resume_schedule', False)]:
                await hub_settings.apply(state, 'reader', dict(change, action=action))
                assert (await hub_settings.settings(state, 'reader'))['schedules'][0]['paused'] is paused
        with patch.object(service, 'control_identity') as control:
            await hub_settings.apply(state, 'reader', dict(action='pause', children=True, id='op'))
            control.assert_awaited_once_with(state, 'reader', 'pause', 'op', hereditary=True)
    asyncio.run(run())


def test_orientation_follows_job_origin_and_never_changes_parent(tmp_path):
    from cointos import hub_settings, knowledge
    state = dict(root=storage.initialize(tmp_path), config={})
    with storage.transaction(tmp_path) as db:
        for key in ('first', 'current'):
            job = dict(id=key, origin='first', parent='owner', state='active')
            if key == 'first':
                job['successor'] = 'current'
            storage.put(db, 'ephemera', key, job)
    folder = tmp_path / 'ephemera' / 'first'
    knowledge.bootstrap(folder, 'Job instructions')
    parent = tmp_path / 'identities' / 'owner'
    knowledge.bootstrap(parent, 'Owner instructions')
    before = knowledge.read(parent, hub_settings.ORIENTATION)
    leaf = knowledge.read(folder, hub_settings.ORIENTATION)
    change = dict(id='edit-job', action='orientation', revision=leaf['revision'],
                  source=leaf['source'].replace('Job instructions', 'Updated instructions'))
    assert asyncio.run(hub_settings.apply(state, 'first', change))['accepted']
    assert knowledge.read(folder, hub_settings.ORIENTATION)['source'] == change['source']
    assert knowledge.read(parent, hub_settings.ORIENTATION)['revision'] == before['revision']


def test_rates_push_phase_changes_and_strip_instance_data():
    async def run():
        calls = []

        async def upstream(request):
            calls.append(request.path)
            response = web.StreamResponse()
            await response.prepare(request)
            for phase in ('decoding', 'prefilling', 'idle'):
                event = dict(now=100, tau_seconds=3, decoding=phase == 'decoding',
                             prefilling=phase == 'prefilling', decode_reading=24, prefill_reading=320,
                             instances={'secret': {'at': 100, 'tokens': 60}},
                             prefill={'secret': {'at': 100, 'tokens': 120}})
                await response.write(b'data: ' + json.dumps(event).encode() + b'\n\n')
            return response

        app = web.Application()
        app.router.add_get('/telemetry/stream', upstream)
        async with TestServer(app) as scheduler:
            state = dict(config={'scheduler_url': str(scheduler.make_url('/'))}, runtime_token='test')
            from types import SimpleNamespace
            stream = await service._chat(SimpleNamespace(method='GET'), state, ['dashboard', 'chat', 'rates'],
                                         {}, paired=True)
            rows = [json.loads(frame[6:]) async for frame in stream]
            assert rows == [dict(at=100, decode_tps=20.0, prefill_tps=40.0)] * 3
            assert calls == ['/telemetry/stream']
    asyncio.run(run())


def test_paired_sse_push_resume_and_revocation(tmp_path):
    state = dict(root=storage.initialize(tmp_path), config={})
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
        storage.put(db, 'identities', 'reader', dict(id='reader', state='active'))
    key = bytes(range(32))
    (tmp_path / channel.KEY).write_bytes(key)
    app = web.Application()
    app['service'] = state
    app.router.add_route('*', '/{path:.*}', service.handle)
    path = '/dashboard/chat/paired'

    async def connect(client, legacy=False):
        hello = await (await client.get(path, headers={} if legacy else {'X-Hub-Channel': 'session'})).read()
        challenge = hello[:32]
        cipher = AESGCM(key if legacy else hello[32:])
        header = b'{"method":"GET","route":"stream?to=reader"}'
        first = channel.seal(cipher, b'header' + challenge, 0, header)
        binding = challenge + first[4:16]
        payload = challenge + first + channel.seal(cipher, b'body' + binding, 1, b'')
        response = await client.post(path, data=payload)
        assert response.status == 200
        aad = b'reply' + binding
        _, status = await channel.read_record(response.content, cipher, aad, 0)
        assert struct.unpack('>I', status) == (200,)
        index = 1

        async def frame():
            nonlocal index
            data = bytearray()
            async with asyncio.timeout(1.5):
                while not data.endswith(b'\n\n'):
                    _, chunk = await channel.read_record(response.content, cipher, aad, index)
                    index += 1
                    if not chunk:
                        return None
                    data.extend(chunk)
            return json.loads(data.removeprefix(b'data: '))
        return response, frame

    def publish(text):
        service.publish(state, dict(stream='agent.messages', type='message.sent',
                                    payload=dict(to='user', text=text)), 'reader')

    async def run():
        async with TestClient(TestServer(app)) as client:
            with patch.object(chat, 'preview', return_value=True):
                live, frame = await connect(client)
                assert await frame() == {'reset': True, 'messages': []}
                publish('live')
                update = await frame()
                assert not update['reset'] and update['messages'][0]['text'] == 'live'
                live.close()
                publish('away')
                resumed, frame = await connect(client, legacy=True)
                update = await frame()
                assert update['reset'] and [m['text'] for m in update['messages']] == ['live', 'away']
                publish('after')
                assert [m['text'] for m in (await frame())['messages']] == ['after']
                (tmp_path / channel.KEY).unlink()
                publish('revoked')
                assert await frame() is None
                resumed.close()
    asyncio.run(run())


def test_android_owner_session_and_transfer(tmp_path):
    storage.initialize(tmp_path)
    from cointos import backend_access, telemetry
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'identities', 'reader', dict(id='reader', station='desktop', instance='active',
                    definition={'context': 'private'}, state='active', backend='desktop'))
        backend_access.set_policy(db, 'reader', ['local'])
        storage.put(db, 'stations', 'desktop', dict(id='desktop', forbidden_roots=['private'],
                    mcp={'private': {'token': 'private'}}))
        storage.put(db, 'context_controls', 'reader', dict(instance='active', state='draining',
                    used=8600, limit=10000, handoff='private'))
        storage.put(db, 'sources', 'other', dict(id='other', kind='telegram', owner='other',
                    stream='other', token='private'))
        storage.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
        storage.put(db, 'sinks', 'sink', dict(id='sink', credentials='private'))
    from cointos import knowledge
    knowledge.bootstrap(tmp_path / 'identities' / 'reader', 'Fixture orientation')
    folder = tmp_path / 'hub-app'
    folder.mkdir()
    (folder / 'app-debug.apk').write_bytes(b'fixture')
    manifest = dict(versionCode=10, versionName='0.10', size=7, sha256='a' * 64)
    (folder / 'version.json').write_text(json.dumps(manifest))
    app = web.Application()
    app['service'] = dict(root=tmp_path, config={})
    app.router.add_route('*', '/{path:.*}', service.handle)
    path = '/dashboard/chat/paired'

    async def run():
        async with TestClient(TestServer(app)) as client:
            async def exchange(route, data=None, tamper=False, expected=200, mime=None):
                hello = await (await client.get(path, headers={'X-Hub-Channel': 'session'})).read()
                assert len(hello) == 64
                challenge = hello[:32]
                cipher = AESGCM(hello[32:])
                header = dict(method='POST' if data is not None else 'GET', route=route, mime=mime)
                first = channel.seal(cipher, b'header' + challenge, 0, json.dumps(header).encode())
                binding = challenge + first[4:16]
                payload = bytearray(challenge + first)
                chunks = [data[i:i+65536] for i in range(0, len(data or b''), 65536)] + [b'']
                for i, chunk in enumerate(chunks, 1):
                    payload += channel.seal(cipher, b'body' + binding, i, chunk)
                payload = bytes(payload)
                if tamper:
                    payload = payload[:-1] + bytes([payload[-1] ^ 1])
                response = await client.post(path, data=payload)
                if tamper:
                    assert response.status == 403
                    return
                assert response.status == 200
                assert (await client.post(path, data=payload)).status == 403
                wire = await response.read()
                assert b'private' not in wire
                reader = asyncio.StreamReader()
                reader.feed_data(wire)
                reader.feed_eof()
                _, status = await channel.read_record(reader, cipher, b'reply' + binding, 0)
                assert struct.unpack('>I', status) == (expected,)
                out = bytearray()
                i = 1
                while True:
                    _, chunk = await channel.read_record(reader, cipher, b'reply' + binding, i)
                    if not chunk:
                        return bytes(out)
                    out.extend(chunk)
                    i += 1

            with patch.object(chat, 'preview', return_value=True):
                import wave
                pcm = bytes(range(256)) * 15000  # Two minutes of mono PCM16 at 16 kHz

                def recognize(path, *, timeout):
                    assert timeout == 120
                    with wave.open(str(path)) as audio:
                        assert audio.getparams()[:4] == (1, 2, 16000, len(pcm) // 2)
                        assert audio.readframes(len(pcm)) == pcm
                    return {'status': 'ok', 'text': 'Keep this in my draft.'}

                with patch('cointos.local_asr.transcribe_audio', side_effect=recognize) as asr:
                    await exchange('dictate', expected=404)
                    await exchange('dictate', b'xx', expected=415)
                    await exchange('dictate', b'', expected=400, mime='audio/pcm')
                    await exchange('dictate', b'x', expected=400, mime='audio/pcm')
                    with patch.object(chat, 'MAX_DICTATION_BYTES', 65536):
                        await exchange('dictate', pcm[:65538], expected=413, mime='audio/pcm')
                    await exchange('dictate', b'xx', tamper=True, mime='audio/pcm')
                    assert (await client.post('/dashboard/chat/dictate', json={})).status == 401
                    asr.assert_not_called()
                    result = await exchange('dictate', pcm, mime='audio/pcm')
                    assert json.loads(result) == {'text': 'Keep this in my draft.'}
                    assert not asr.call_args.args[0].exists()
                    asr.side_effect = None
                    asr.return_value = {'status': 'failed', 'error': 'private'}
                    assert not await exchange('dictate', b'xx', expected=503, mime='audio/pcm')
                from cointos import hub_speech
                route = 'dictate?live=x&offset=0&start=1&finish=1'
                with patch.object(hub_speech.Stream, 'decisions', return_value=b'\1'), \
                        patch.object(hub_speech, 'decode', return_value='done') as decode:
                    await exchange('dictate?live=x&offset=1024', b'xx', expected=410, mime='audio/pcm')
                    first = await exchange(route, bytes(1024), mime='audio/pcm')
                    assert json.loads(first)['finals'] == ['done']
                    assert first == await exchange(route, bytes(1024), mime='audio/pcm')
                    await exchange(route, b'xx', expected=409, mime='audio/pcm')
                    decode.assert_called_once()
                await hub_speech.shutdown(app['service']['hub_speech'])
                # Cold launch starts multiple independent exchanges before any key exists.
                reviews, version, apk, roster = await asyncio.gather(*(
                    exchange(route) for route in ('authenticate', 'app/version', 'app/download', 'agents')))
                assert reviews == b'[]' and json.loads(version) == manifest and apk == b'fixture'
                assert json.loads(roster) and not (tmp_path / channel.KEY).exists()
                # An obsolete legacy credential cannot redirect a new session or cause a write retry.
                (tmp_path / channel.KEY).write_bytes(bytes(range(32)))
                assert json.loads(await exchange('app/version')) == manifest
                assert await exchange('app/download') == b'fixture'
                with patch.object(service, 'runtime', return_value={
                        'desktop': {'location': 'local'}, 'other/private': {'location': 'hosted'}}):
                    info = json.loads(await exchange('settings?to=reader'))
                    assert 'private' not in str(info)
                    assert info['context']['held'] and info['context']['used'] == 8600
                    assert info['access']['forbidden_roots'] == info['access']['mcp'] == 1
                    assert 'telegram' not in info['connections']
                    assert info['delegation'] == ['desktop']
                    leaf = info['orientation']
                    assert '![[how/to/handle/events.md]]' in leaf['source']
                    assert set(leaf) == {'source', 'revision'}
                    change = dict(leaf, action='orientation', id='edit',
                                  source=leaf['source'].replace('Fixture orientation', 'New orientation'))
                    assert json.loads(await exchange('settings?to=reader', json.dumps(change).encode()))['accepted']
                    updated = json.loads(await exchange('settings?to=reader'))['orientation']
                    assert updated['source'] == change['source'] and updated['revision'] != leaf['revision']
                    await exchange('settings?to=reader', json.dumps(dict(change, source='stale')).encode(), expected=400)
                with patch.object(telemetry, 'snapshot', return_value={
                        'scheduler': {'available': True}, 'generation': {'running': 2}, 'memory': {}}), \
                     patch.object(service, 'runtime', return_value={'max_local_agents': 4, 'password': 'private'}):
                    system = json.loads(await exchange('scheduler'))
                    assert 'private' not in str(system)
                    assert system['limits']['max_local_agents'] == 4
                    assert system['queue']['running'] == 2 and system['connections']['telegram'] == 1
                    await exchange('scheduler', b'{"max_local_agents":9}', expected=400)
                    await exchange('settings?to=reader', b'{"action":"backend-policy","id":"op"}', expected=400)
                from cointos import hub_settings
                with patch.object(hub_settings, 'apply', return_value={'accepted': True}) as apply:
                    change = dict(action='pause', id='operator')
                    assert json.loads(await exchange('settings?to=reader', json.dumps(change).encode()))['accepted']
                    apply.assert_awaited_once_with(app['service'], 'reader', change)
                (tmp_path / channel.KEY).unlink()
                data = b'private' * 12000
                await exchange('attachments?name=private', data, tamper=True)
                assert not list((tmp_path / 'chat-attachments').iterdir())
                info = json.loads(await exchange('attachments?name=private', data))
                await exchange(info['url'].removeprefix('/dashboard/chat/'), expected=404)
                await exchange('messages', json.dumps(dict(id='upload', to='reader', text=info['url'])).encode())
                assert await exchange(info['url'].removeprefix('/dashboard/chat/')) == data
                voice = dict(id='spoken', to='reader', text='Fixture phrase', dictated=True)
                receipt = await exchange('messages', json.dumps(voice).encode())
                assert await exchange('messages', json.dumps(voice).encode()) == receipt
                await exchange('messages', json.dumps(dict(voice, dictated=False)).encode(), expected=400)
                typed, spoken = json.loads(await exchange('messages?to=reader'))
                assert 'dictated' not in typed and spoken['dictated'] is True and spoken['mine']
                assert not (tmp_path / channel.KEY).exists()
    asyncio.run(run())
