import json
from pathlib import Path
import tempfile
import unittest

from aiohttp import web
from cointos.codex_steer import NoActiveTurn, SteeringUnavailable, steer


class NativeSteerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cx-steer-')
        self.addCleanup(self.tmp.cleanup)
        self.socket = Path(self.tmp.name)/'rpc.sock'
        self.calls = []
        self.status = 'active'
        self.race = False
        self.wrong_turn = False
        async def handle(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                value = json.loads(message.data)
                if 'id' not in value:
                    continue
                method, params = value['method'], value['params']
                self.calls.append((method, params))
                if method == 'initialize':
                    result = {}
                elif method == 'thread/read':
                    self.assertFalse(params['includeTurns'])
                    result = {'thread': {'status': {'type': self.status}}}
                elif method == 'thread/turns/list':
                    self.assertEqual((params['limit'], params['itemsView']), (1, 'notLoaded'))
                    result = {'data': [{'id': 'active-turn', 'status': 'inProgress'}]}
                elif method == 'turn/start':
                    result = {'turn': {'id': 'active-turn'}}
                    self.status = 'active'
                elif method == 'turn/steer':
                    if self.race:
                        await ws.send_json({'id': value['id'], 'error': {'code': -1, 'message': 'changed'}})
                        continue
                    result = {'turnId': 'other-turn' if self.wrong_turn else 'active-turn'}
                else:
                    self.fail('Unexpected delivery method: '+method)
                await ws.send_json({'method': 'unrelated/notification', 'params': {}})
                await ws.send_json({'id': value['id'], 'result': result})
            return ws
        app = web.Application()
        app.router.add_get('/', handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.UnixSite(self.runner, str(self.socket)).start()

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def test_active_turn_receives_steer_with_precondition_and_stable_message_id(self):
        for _ in range(2):
            result = await steer('thread', 'external observation', 'evt-one', socket=self.socket)
            self.assertEqual(result['mode'], 'steer')
            self.assertEqual(result['turnId'], 'active-turn')
        calls = [p for method, p in self.calls if method == 'turn/steer']
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[0]['expectedTurnId'], 'active-turn')
        self.assertEqual(calls[0]['input'][0]['text'], 'external observation')
        self.assertFalse(any('queue' in method or method == 'turn/start' for method, _ in self.calls))

    async def test_voice_wakes_idle_then_steers_same_turn(self):
        self.status = 'idle'
        first = await steer('thread', 'first', 'evt-one', socket=self.socket, voice=True)
        second = await steer('thread', 'second', 'evt-two', socket=self.socket, voice=True)
        self.assertEqual((first['mode'], second['mode']), ('start', 'steer'))
        self.assertEqual(first['turnId'], second['turnId'])
        starts = [p for method, p in self.calls if method == 'turn/start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]['input'][0]['text'], 'first')
        for self.status in ('notLoaded', 'systemError'):
            with self.assertRaises(NoActiveTurn):
                await steer('thread', 'voice', 'evt-three', socket=self.socket, voice=True)

    async def test_idle_is_not_queued_or_started(self):
        self.status = 'idle'
        with self.assertRaises(NoActiveTurn):
            await steer('thread', 'observation', 'evt-idle', socket=self.socket)
        self.assertEqual([m for m, _ in self.calls], ['initialize', 'thread/read'])

    async def test_changed_turn_is_not_silently_delivered_elsewhere(self):
        self.race = True
        with self.assertRaisesRegex(SteeringUnavailable, 'codex-rpc-error:turn/steer'):
            await steer('thread', 'observation', 'evt-race', socket=self.socket)
        self.assertFalse(any('queue' in m or m == 'turn/start' for m, _ in self.calls))

    async def test_ack_must_match_expected_active_turn(self):
        self.wrong_turn = True
        with self.assertRaisesRegex(SteeringUnavailable, 'turn-mismatch'):
            await steer('thread', 'observation', 'evt-mismatch', socket=self.socket)
