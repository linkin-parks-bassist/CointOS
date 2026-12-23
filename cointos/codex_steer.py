"""Native voice start and active-turn delivery; deliberately no conversation-queue fallback."""
import asyncio
import json
import os
from pathlib import Path
import uuid

import aiohttp


class SteeringUnavailable(Exception):
    pass


class NoActiveTurn(SteeringUnavailable):
    pass


class Control:
    def __init__(self, socket=None):
        self.socket = Path(socket or Path(os.environ.get('CODEX_HOME', Path.home()/'.codex')) /
                           'app-server-control/app-server-control.sock')
        self.sequence = 0

    async def __aenter__(self):
        connector = aiohttp.UnixConnector(path=str(self.socket))
        self.session = aiohttp.ClientSession(connector=connector,
                                             timeout=aiohttp.ClientTimeout(total=10))
        try:
            self.ws = await self.session.ws_connect('http://localhost/')
            await self.rpc('initialize', {'clientInfo': {'name': 'cointos-events', 'version': '1'},
                                         'capabilities': {'experimentalApi': True}})
            await self.ws.send_json({'method': 'initialized'})
            return self
        except BaseException:
            if hasattr(self, 'ws'):
                await self.ws.close()
            await self.session.close()
            raise

    async def __aexit__(self, *args):
        await self.ws.close()
        await self.session.close()

    async def rpc(self, method, params):
        self.sequence += 1
        ident = self.sequence
        await self.ws.send_json({'id': ident, 'method': method, 'params': params})
        async def response():
            async for item in self.ws:
                if item.type != aiohttp.WSMsgType.TEXT:
                    raise SteeringUnavailable('codex-control-closed')
                message = json.loads(item.data)
                if message.get('id') != ident:
                    continue
                if 'error' in message:
                    raise SteeringUnavailable('codex-rpc-error:' + method)
                return message['result']
            raise SteeringUnavailable('codex-control-closed')
        return await asyncio.wait_for(response(), 10)

    async def active_turn(self, thread, *, voice=False, start_if_idle=False):
        allow_start = bool(voice or start_if_idle)
        value = await self.rpc('thread/read', {'threadId': thread, 'includeTurns': False})
        status = value['thread']['status']['type']
        if allow_start and status == 'idle':
            return None
        if status != 'active':
            raise NoActiveTurn('codex-thread-has-no-active-turn')
        value = await self.rpc('thread/turns/list', {
            'threadId': thread, 'limit': 1, 'sortDirection': 'desc', 'itemsView': 'notLoaded'})
        turns = value.get('data', [])
        if not turns or turns[0]['status'] != 'inProgress':
            if allow_start:
                recheck = await self.rpc('thread/read', {'threadId': thread, 'includeTurns': False})
                if recheck['thread']['status']['type'] == 'idle':
                    return None
            raise NoActiveTurn('codex-thread-has-no-active-turn')
        return turns[0]['id']

    async def steer(self, thread, text, event_id, *, voice=False, start_if_idle=False):
        allow_start = bool(voice or start_if_idle)
        params = {
            'threadId': thread,
            'clientUserMessageId': str(uuid.uuid5(uuid.NAMESPACE_URL, 'cointos:' + event_id)),
            'input': [{'type': 'text', 'text': text}],
        }
        attempted_turn = None
        for attempt in range(2 if allow_start else 1):
            turn = await self.active_turn(thread, start_if_idle=allow_start)
            if turn is None:
                try:
                    result = await self.rpc('turn/start', params)
                except SteeringUnavailable as error:
                    if attempt == 0 and allow_start and str(error) == 'codex-rpc-error:turn/start':
                        continue
                    raise
                started = (result.get('turn') or {}).get('id')
                if not started:
                    raise SteeringUnavailable('codex-start-missing-turn')
                return {'mode': 'start', 'threadId': thread, 'turnId': started, 'eventId': event_id}
            if attempted_turn is not None and turn == attempted_turn:
                raise SteeringUnavailable('codex-rpc-error:turn/steer')
            attempted_turn = turn
            try:
                result = await self.rpc('turn/steer', dict(params, expectedTurnId=turn))
            except SteeringUnavailable as error:
                if attempt == 0 and allow_start and str(error) == 'codex-rpc-error:turn/steer':
                    continue
                raise
            if result.get('turnId') != turn:
                raise SteeringUnavailable('codex-steer-turn-mismatch')
            return {'mode': 'steer', 'threadId': thread, 'turnId': turn, 'eventId': event_id}
        raise SteeringUnavailable('codex-dispatch-race-exhausted')


async def steer(thread, text, event_id, *, voice=False, start_if_idle=False, socket=None):
    try:
        async with Control(socket) as control:
            return await control.steer(thread, text, event_id, voice=voice, start_if_idle=start_if_idle)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        raise SteeringUnavailable('codex-control-unavailable') from None
