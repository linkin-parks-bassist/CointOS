"""Paired Android traffic inside owner-only Tailscale Serve. See README for wire format."""
import argparse
import asyncio
import base64
import contextlib
import inspect
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl

from aiohttp import web
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .chat import HEADERS

BLOCK = 65536
KEY = 'hub-device.key'
ROUTES = {'agents', 'messages', 'overview', 'metrics', 'rates', 'gauges', 'authenticate', 'transcript', 'stream',
          'attachments', 'app/version', 'app/download', 'settings', 'scheduler'}


def enroll(root):
    """One device per profile. Explicit revocation required before replacing it."""
    key = secrets.token_bytes(32)
    with os.fdopen(os.open(root / KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(key)
    return base64.urlsafe_b64encode(key).decode().rstrip('=')


def main():
    parser = argparse.ArgumentParser(description='Pair Android Hub from a trusted controller terminal')
    parser.add_argument('operation', choices=['pair', 'revoke'])
    parser.add_argument('--root', type=Path, default=Path.home() / '.local/state/cointos/cointel')
    args = parser.parse_args()
    if args.operation == 'revoke':
        (args.root / KEY).unlink(missing_ok=True)
        return
    if not sys.stdout.isatty():
        parser.error('pair from a trusted interactive terminal')
    try:
        print('Enter in Hub → Server. Keep this secret off chat and logs:\n' + enroll(args.root))
    except FileExistsError:
        parser.error('already paired; revoke before pairing another device')


def seal(cipher, aad, index, data):
    nonce = secrets.token_bytes(12)
    record = nonce + cipher.encrypt(nonce, data, aad + struct.pack('>I', index))
    return struct.pack('>I', len(record)) + record


async def read_record(stream, cipher, aad, index):
    size, = struct.unpack('>I', await stream.readexactly(4))
    if not 28 <= size <= BLOCK + 28:
        raise ValueError('invalid frame length')
    record = await stream.readexactly(size)
    nonce = record[:12]
    return nonce, cipher.decrypt(nonce, record[12:], aad + struct.pack('>I', index))


class Body:
    def __init__(self, stream, cipher, aad):
        self.stream, self.cipher, self.aad = stream, cipher, aad

    async def iter_chunked(self, _):
        index = 1
        while True:
            _, chunk = await read_record(self.stream, self.cipher, self.aad, index)
            if not chunk:
                return
            yield chunk
            index += 1


async def dispatch(service, handler, header, content):
    route, _, query = header['route'].partition('?')
    method = header['method']
    if method not in ('GET', 'POST') or (route not in ROUTES and not route.startswith('attachments/')):
        raise web.HTTPNotFound()
    inner = SimpleNamespace(method=method, query=dict(parse_qsl(query)), content=content,
                            content_type=header.get('mime') or 'application/octet-stream')
    body = {}
    if method != 'POST' or route != 'attachments':
        raw = bytearray()
        async for chunk in content.iter_chunked(BLOCK):
            raw.extend(chunk)
            if len(raw) > 1024 * 1024:
                raise web.HTTPRequestEntityTooLarge(max_size=1024 * 1024, actual_size=len(raw))
        if raw:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError('expected object')
    return await handler(inner, service, ['dashboard', 'chat', *route.split('/')], body, paired=True)


async def stream_reply(request, service, key, cipher, aad, frames):
    """Encrypt the same SSE frames as browser chat; recheck revocation before each push."""
    response = web.StreamResponse(headers={**HEADERS, 'Content-Type': 'application/octet-stream'})
    index = 1
    async with contextlib.aclosing(frames):
        try:
            async for frame in frames:
                if request.transport is None or (service['root'] / KEY).read_bytes() != key:
                    break
                if not response.prepared:
                    await response.prepare(request)
                    await response.write(seal(cipher, aad, 0, struct.pack('>I', 200)))
                for offset in range(0, len(frame), BLOCK):
                    await response.write(seal(cipher, aad, index, frame[offset:offset + BLOCK]))
                    index += 1
        except web.HTTPNotFound:
            return await respond(request, cipher, aad, web.Response(status=404))
        except (ConnectionError, FileNotFoundError):
            pass
    if not response.prepared:
        if (service['root'] / KEY).exists() and (service['root'] / KEY).read_bytes() == key:
            return await respond(request, cipher, aad, web.Response(status=503))
        raise web.HTTPForbidden()
    if request.transport is not None:
        await response.write(seal(cipher, aad, index, b''))
    return response


async def respond(request, cipher, aad, result):
    response = web.StreamResponse(headers=HEADERS)
    await response.prepare(request)
    await response.write(seal(cipher, aad, 0, struct.pack('>I', result.status)))
    index = 1
    if isinstance(result, web.FileResponse):
        with result._path.open('rb') as f:
            while chunk := await asyncio.to_thread(f.read, BLOCK):
                await response.write(seal(cipher, aad, index, chunk))
                index += 1
    else:
        body = result.body or b''
        for offset in range(0, len(body), BLOCK):
            await response.write(seal(cipher, aad, index, body[offset:offset + BLOCK]))
            index += 1
    await response.write(seal(cipher, aad, index, b''))
    await response.write_eof()
    return response


async def handle(request, service, handler):
    challenges = service.setdefault('hub_challenges', {})
    if request.method == 'GET':
        while len(challenges) >= 128:
            challenges.pop(next(iter(challenges)))
        challenge = secrets.token_bytes(32)
        challenges[challenge] = time.monotonic() + 60
        return web.Response(body=challenge, headers=HEADERS)
    if request.method != 'POST':
        raise web.HTTPMethodNotAllowed(request.method, ['GET', 'POST'])
    stream = request.content
    try:
        challenge = await stream.readexactly(32)
        if challenges.pop(challenge, 0) <= time.monotonic():
            raise web.HTTPForbidden()
        key = (service['root'] / KEY).read_bytes()
        cipher = AESGCM(key)
        nonce, raw = await read_record(stream, cipher, b'header' + challenge, 0)
        binding = challenge + nonce
        header = json.loads(raw)
        content = Body(stream, cipher, b'body' + binding)
        try:
            result = await dispatch(service, handler, header, content)
        except web.HTTPException as error:
            result = web.Response(status=error.status)
        except (ValueError, KeyError, TypeError, AttributeError):
            result = web.Response(status=400)
    except (InvalidTag, FileNotFoundError, asyncio.IncompleteReadError, ValueError):
        raise web.HTTPForbidden() from None
    if inspect.isasyncgen(result):
        tasks = service.setdefault('stream_tasks', set())
        task = asyncio.current_task()
        tasks.add(task)
        try:
            return await stream_reply(request, service, key, cipher, b'reply' + binding, result)
        finally:
            tasks.discard(task)
    return await respond(request, cipher, b'reply' + binding, result)


if __name__ == '__main__':
    main()
