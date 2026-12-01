"""Upper-layer async SSE client for runtime lifecycle events.

Consumes GET /events?follow=1&channel=lifecycle&after=N with Bearer auth and
reconnects from the caller-supplied durable cursor. Holds no independent
lifecycle state or cursor authority.
"""
import asyncio
import contextlib
import json
from urllib.parse import urlencode

import aiohttp


async def _sleep_or_stop(delay, stop_event):
    if stop_event is None:
        await asyncio.sleep(delay)
        return False
    if stop_event.is_set():
        return True
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except asyncio.TimeoutError:
        return stop_event.is_set()


async def _iter_sse_frames(content):
    """Parse an aiohttp StreamReader into (event_id, data_text) SSE frames."""
    buffer = bytearray()
    event_id = None
    data_lines = []

    async for chunk in content.iter_any():
        if not chunk:
            continue
        buffer.extend(chunk)
        while True:
            newline = buffer.find(b'\n')
            if newline < 0:
                break
            raw_line = bytes(buffer[:newline])
            del buffer[:newline + 1]
            if raw_line.endswith(b'\r'):
                raw_line = raw_line[:-1]
            line = raw_line.decode('utf-8')
            if line == '':
                if data_lines:
                    yield event_id, '\n'.join(data_lines)
                    data_lines = []
                event_id = None
                continue
            if line.startswith(':'):
                continue
            field, sep, value = line.partition(':')
            if sep and value.startswith(' '):
                value = value[1:]
            if field == 'data':
                data_lines.append(value)
            elif field == 'id' and '\x00' not in value:
                event_id = value


def _decode_lifecycle_event(event_id, raw_data):
    event = json.loads(raw_data)
    if not isinstance(event, dict):
        raise ValueError('lifecycle SSE payload must be a JSON object')
    seq = event.get('seq')
    if type(seq) is not int or seq < 1:
        raise ValueError('lifecycle event missing positive integer seq')
    if event_id is not None:
        try:
            frame_id = int(event_id)
        except ValueError as error:
            raise ValueError('lifecycle SSE id must be an integer seq') from error
        if frame_id != seq:
            raise ValueError('lifecycle SSE id does not match event seq')
    return event


async def iter_lifecycle_events(
    scheduler_url,
    runtime_token,
    *,
    after=0,
    owner=None,
    session=None,
    reconnect_delay=0.25,
    max_reconnect_delay=5.0,
    sock_read_timeout=60.0,
    stop_event=None,
):
    """Yield durable runtime lifecycle events starting strictly after the given cursor.

    The caller owns durable cursor persistence; this iterator only tracks the
    in-flight session cursor to preserve id/gap replay across reconnects.
    """
    if not isinstance(scheduler_url, str) or not scheduler_url.strip():
        raise ValueError('scheduler_url must be a nonempty string')
    if not isinstance(runtime_token, str) or not runtime_token.strip():
        raise ValueError('runtime_token must be a nonempty string')
    if type(after) is not int or after < 0:
        raise ValueError('after cursor must be a non-negative integer')
    if reconnect_delay < 0 or max_reconnect_delay < reconnect_delay:
        raise ValueError('invalid reconnect delay bounds')

    base_url = scheduler_url.rstrip('/')
    cursor = after
    delay = reconnect_delay
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=sock_read_timeout)
    owns_session = session is None
    client = aiohttp.ClientSession(timeout=timeout) if owns_session else session

    try:
        while stop_event is None or not stop_event.is_set():
            params = {'follow': '1', 'channel': 'lifecycle', 'after': str(cursor)}
            if owner is not None:
                params['owner'] = owner
            url = f'{base_url}/events?{urlencode(params)}'
            headers = {
                'Authorization': f'Bearer {runtime_token}',
                'Accept': 'text/event-stream',
            }
            if cursor > 0:
                headers['Last-Event-ID'] = str(cursor)

            try:
                async with client.get(url, headers=headers, timeout=timeout) as response:
                    if response.status in (400, 401, 403):
                        response.raise_for_status()
                    if response.status != 200:
                        raise aiohttp.ClientResponseError(
                            response.request_info,
                            response.history,
                            status=response.status,
                            message=f'unexpected lifecycle stream status {response.status}',
                            headers=response.headers,
                        )
                    delay = reconnect_delay
                    async for event_id, raw_data in _iter_sse_frames(response.content):
                        if stop_event is not None and stop_event.is_set():
                            return
                        event = _decode_lifecycle_event(event_id, raw_data)
                        seq = event['seq']
                        if seq <= cursor:
                            continue
                        cursor = seq
                        yield event
            except asyncio.CancelledError:
                raise
            except aiohttp.ClientResponseError as error:
                if error.status in (400, 401, 403):
                    raise
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError):
                pass

            if await _sleep_or_stop(delay, stop_event):
                return
            delay = min(max(delay * 2, reconnect_delay), max_reconnect_delay)
    finally:
        if owns_session:
            with contextlib.suppress(Exception):
                await client.close()
