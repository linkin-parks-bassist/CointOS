import asyncio
import base64
import json
import struct
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cointos import chat, hub_channel as channel, service, storage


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
                             instances={'secret': {'at': 100, 'tokens': 500}})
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
            assert rows == [dict(at=100, decode_tps=d, prefill_tps=p) for d, p in ((24, 0), (0, 320), (0, 0))]
            assert calls == ['/telemetry/stream']
    asyncio.run(run())


def test_paired_sse_push_resume_and_revocation(tmp_path):
    state = dict(root=storage.initialize(tmp_path), config={})
    with storage.transaction(tmp_path) as db:
        storage.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
        storage.put(db, 'identities', 'reader', dict(id='reader', state='active'))
    key = channel.enroll(tmp_path)
    cipher = AESGCM(base64.urlsafe_b64decode(key + '='))
    app = web.Application()
    app['service'] = state
    app.router.add_route('*', '/{path:.*}', service.handle)
    path = '/dashboard/chat/paired'

    async def connect(client):
        challenge = await (await client.get(path)).read()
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
                resumed, frame = await connect(client)
                update = await frame()
                assert update['reset'] and [m['text'] for m in update['messages']] == ['live', 'away']
                publish('after')
                assert [m['text'] for m in (await frame())['messages']] == ['after']
                (tmp_path / channel.KEY).unlink()
                publish('revoked')
                assert await frame() is None
                resumed.close()
    asyncio.run(run())


def test_android_enrollment_and_transfer(tmp_path):
    code = channel.enroll(tmp_path)
    assert len(code) == 43 and (tmp_path / channel.KEY).stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        channel.enroll(tmp_path)
    cipher = AESGCM(base64.urlsafe_b64decode(code + '='))
    app = web.Application()
    app['service'] = dict(root=tmp_path, config={})
    app.router.add_route('*', '/{path:.*}', service.handle)
    path = '/dashboard/chat/paired'

    async def run():
        async with TestClient(TestServer(app)) as client:
            async def exchange(route, data=None, tamper=False, revoked=False):
                challenge = await (await client.get(path)).read()
                header = dict(method='POST' if data is not None else 'GET', route=route)
                first = channel.seal(cipher, b'header' + challenge, 0, json.dumps(header).encode())
                binding = challenge + first[4:16]
                payload = challenge + first
                chunks = [data[i:i+65536] for i in range(0, len(data or b''), 65536)] + [b'']
                for i, chunk in enumerate(chunks, 1):
                    payload += channel.seal(cipher, b'body' + binding, i, chunk)
                if tamper:
                    payload = payload[:-1] + bytes([payload[-1] ^ 1])
                response = await client.post(path, data=payload)
                if tamper or revoked:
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
                assert struct.unpack('>I', status) == (200,)
                out = bytearray()
                i = 1
                while True:
                    _, chunk = await channel.read_record(reader, cipher, b'reply' + binding, i)
                    if not chunk:
                        return bytes(out)
                    out.extend(chunk)
                    i += 1

            with patch.object(chat, 'preview', return_value=True):
                assert await exchange('authenticate') == b'[]'
                data = b'private' * 12000
                await exchange('attachments?name=private', data, tamper=True)
                assert not list((tmp_path / 'chat-attachments').iterdir())
                info = json.loads(await exchange('attachments?name=private', data))
                assert await exchange(info['url'].removeprefix('/dashboard/chat/')) == data
                (tmp_path / channel.KEY).unlink()
                await exchange('authenticate', revoked=True)
    asyncio.run(run())
