import asyncio
import base64
import json
import struct
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cointos import chat, hub_channel as channel, service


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
