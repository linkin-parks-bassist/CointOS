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

    async def active_turn(self, thread, *, voice=False):
        value = await self.rpc('thread/read', {'threadId': thread, 'includeTurns': False})
        status = value['thread']['status']['type']
        if voice and status == 'idle':
            return None
        if status != 'active':
            raise NoActiveTurn('codex-thread-has-no-active-turn')
        value = await self.rpc('thread/turns/list', {
            'threadId': thread, 'limit': 1, 'sortDirection': 'desc', 'itemsView': 'notLoaded'})
        turns = value.get('data', [])
        if not turns or turns[0]['status'] != 'inProgress':
            raise NoActiveTurn('codex-thread-has-no-active-turn')
        return turns[0]['id']

    async def steer(self, thread, text, event_id, *, voice=False):
        turn = await self.active_turn(thread, voice=voice)
        params = {
            'threadId': thread,
            'clientUserMessageId': str(uuid.uuid5(uuid.NAMESPACE_URL, 'cointos:' + event_id)),
            'input': [{'type': 'text', 'text': text}],
        }
        if turn is None:
            result = await self.rpc('turn/start', params)
            started = (result.get('turn') or {}).get('id')
            if not started:
                raise SteeringUnavailable('codex-start-missing-turn')
            return {'mode': 'start', 'threadId': thread, 'turnId': started, 'eventId': event_id}
        result = await self.rpc('turn/steer', dict(params, expectedTurnId=turn))
        if result.get('turnId') != turn:
            raise SteeringUnavailable('codex-steer-turn-mismatch')
        return {'mode': 'steer', 'threadId': thread, 'turnId': turn, 'eventId': event_id}


async def steer(thread, text, event_id, *, voice=False, socket=None):
    try:
        async with Control(socket) as control:
            return await control.steer(thread, text, event_id, voice=voice)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        raise SteeringUnavailable('codex-control-unavailable') from None
