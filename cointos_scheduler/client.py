"""Public HTTP client; consumers never import scheduler or storage internals."""
import base64
import hashlib
import http.client
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

from .transcript import transcript_page as transcript_page

_POOL = threading.local()


def _pooled_request(full_url, *, method, body, headers, timeout):
    parsed = urllib.parse.urlsplit(full_url)
    target = parsed.path + (('?' + parsed.query) if parsed.query else '')
    conns = getattr(_POOL, 'conns', None)
    if conns is None:
        conns = {}
        _POOL.conns = conns
    key = (parsed.scheme, parsed.hostname, parsed.port)
    req_headers = {**headers, 'Connection': 'keep-alive'}
    for attempt in range(2):
        conn = conns.get(key)
        reused = conn is not None and conn.sock is not None
        if not reused:
            cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
            conn = cls(parsed.hostname, parsed.port, timeout=timeout)
            conns[key] = conn
        else:
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
        sent = False
        try:
            conn.request(method, target, body=body, headers=req_headers)
            sent = True
            response = conn.getresponse()
            raw = response.read()
            status = response.status
            if response.will_close:
                conns.pop(key, None)
                conn.close()
            return status, raw
        except (http.client.HTTPException, BrokenPipeError, ConnectionResetError, EOFError) as error:
            conns.pop(key, None)
            try:
                conn.close()
            except Exception:
                pass
            if reused and attempt == 0 and (method in ('GET', 'HEAD') or not sent):
                continue
            raise urllib.error.URLError(error) from None
        except OSError as error:
            conns.pop(key, None)
            try:
                conn.close()
            except Exception:
                pass
            raise urllib.error.URLError(error) from None


def native_message_id(request_id):
    encoded = json.dumps(request_id, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode()
    return 'msg_' + hashlib.sha256(encoded).hexdigest()[:32]


def opencode(url, password, action, body=None, method=None, *, timeout=None):
    """Call the native API of an independently owned OpenCode server."""
    authorization = base64.b64encode(('opencode:' + password).encode()).decode()
    req_method = method or ('POST' if body is not None else 'GET')
    payload = None if body is None else json.dumps(body).encode()
    status, raw = _pooled_request(
        url + '/api/' + action,
        method=req_method,
        body=payload,
        headers={'Authorization': 'Basic ' + authorization, 'Content-Type': 'application/json'},
        timeout=timeout,
    )
    if status >= 400:
        raise urllib.error.HTTPError(url + '/api/' + action, status, raw.decode('utf-8', 'replace'), {}, None)
    return json.loads(raw) if raw else None


def call(url, token, action, body=None, *, timeout=30):
    full_url = url.rstrip('/') + '/' + action.lstrip('/')
    req_method = 'POST' if body is not None else 'GET'
    payload = None if body is None else json.dumps(body).encode()
    status, raw = _pooled_request(
        full_url,
        method=req_method,
        body=payload,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
        timeout=timeout,
    )
    if status >= 400:
        try:
            detail = json.loads(raw).get('error', 'request refused')
        except (OSError, ValueError, TypeError):
            detail = 'request refused'
        raise ValueError(f'HTTP {status}: {detail}') from None
    return json.loads(raw)


def outputs(url, token, instance, after=0):
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/events?after=' + str(after))


def watch(url, token, instance, after=0):
    action = 'instances/' + urllib.parse.quote(instance, safe='') + '/events?follow=1&after=' + str(after)
    request = urllib.request.Request(url.rstrip('/') + '/' + action, headers={'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(request, timeout=None) as response:
        for line in response:
            if line.startswith(b'data:'):
                yield json.loads(line[5:])


def inputs(url, token, instance, text, *, id=None, context=None, mode='inject', timeout=30):
    payload = {'text': text, 'mode': mode}
    if id is not None:
        payload['id'] = id
    if context is not None:
        payload['context'] = context
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/inputs', payload, timeout=timeout)


input = inputs


def transcript(url, token, instance, *, timeout=30):
    return call(url, token, 'instances/' + urllib.parse.quote(instance, safe='') + '/transcript', timeout=timeout)


async def viewer_deltas(url, token_file, instance):
    """Observe the local viewer's native session without enabling diagnostic logs."""
    import asyncio
    from pathlib import Path
    import aiohttp

    token_path = Path(token_file).expanduser()
    binding = await asyncio.to_thread(call, url, token_path.read_text().strip(),
                                      'instances/' + urllib.parse.quote(instance, safe=''), timeout=3)
    if not binding.get('server_url') or binding['state'] in ('deleted', 'complete', 'stopped', 'failed'):
        return
    password = (token_path.parent / 'instances' / instance / 'password').read_text()
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=3)
    async with aiohttp.ClientSession(timeout=timeout, read_bufsize=2**22) as session:
        async with session.get(binding['server_url'] + '/api/event', allow_redirects=False,
                               auth=aiohttp.BasicAuth('opencode', password)) as response:
            response.raise_for_status()
            async for line in response.content:
                if not line.startswith(b'data:'):
                    continue
                event = json.loads(line[5:])
                kind, data = event.get('type', ''), event.get('data') or {}
                if kind.startswith(('session.text.', 'session.reasoning.', 'session.tool.')) and data.get('sessionID') == binding['session']:
                    yield kind, data
