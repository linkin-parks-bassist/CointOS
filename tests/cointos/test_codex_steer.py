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

    async def test_addressed_message_wakes_idle_immediately_and_handles_active_to_idle_race(self):
        self.status = 'idle'
        first = await steer('thread', 'hello idle', 'evt-msg-1', socket=self.socket, start_if_idle=True)
        self.assertEqual(first['mode'], 'start')
        self.assertEqual(first['turnId'], 'active-turn')
        second = await steer('thread', 'hello active', 'evt-msg-2', socket=self.socket, start_if_idle=True)
        self.assertEqual(second['mode'], 'steer')
        for self.status in ('notLoaded', 'systemError'):
            with self.assertRaises(NoActiveTurn):
                await steer('thread', 'stopped', 'evt-msg-3', socket=self.socket, start_if_idle=True)

    async def test_dispatch_race_active_to_idle_recovers_without_double_delivery(self):
        # First turn/steer fails because the active turn just finished; recheck sees idle and starts once.
        self.calls.clear()
        orig_socket = self.socket
        tmp = tempfile.TemporaryDirectory(prefix='cx-race-')
        self.addCleanup(tmp.cleanup)
        sock = Path(tmp.name)/'race.sock'
        state = {'status': 'active', 'steers': 0, 'starts': 0, 'msg_ids': []}

        async def handle(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                value = json.loads(message.data)
                if 'id' not in value:
                    continue
                method, params = value['method'], value['params']
                if method == 'initialize':
                    result = {}
                elif method == 'thread/read':
                    result = {'thread': {'status': {'type': state['status']}}}
                elif method == 'thread/turns/list':
                    result = {'data': [{'id': 'turn-1', 'status': 'inProgress'}]}
                elif method == 'turn/steer':
                    state['steers'] += 1
                    state['msg_ids'].append(params['clientUserMessageId'])
                    state['status'] = 'idle'
                    await ws.send_json({'id': value['id'], 'error': {'code': -1, 'message': 'turn ended'}})
                    continue
                elif method == 'turn/start':
                    state['starts'] += 1
                    state['msg_ids'].append(params['clientUserMessageId'])
                    state['status'] = 'active'
                    result = {'turn': {'id': 'turn-2'}}
                else:
                    self.fail('Unexpected method: ' + method)
                await ws.send_json({'id': value['id'], 'result': result})
            return ws

        app = web.Application()
        app.router.add_get('/', handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.UnixSite(runner, str(sock)).start()

        receipt = await steer('thread', 'race msg', 'evt-race-1', socket=sock, start_if_idle=True)
        self.assertEqual(receipt['mode'], 'start')
        self.assertEqual(receipt['turnId'], 'turn-2')
        self.assertEqual((state['steers'], state['starts']), (1, 1))
        self.assertEqual(len(set(state['msg_ids'])), 1)

    async def test_dispatch_race_idle_to_active_recovers_with_steer(self):
        tmp = tempfile.TemporaryDirectory(prefix='cx-race2-')
        self.addCleanup(tmp.cleanup)
        sock = Path(tmp.name)/'race2.sock'
        state = {'status': 'idle', 'steers': 0, 'starts': 0, 'msg_ids': []}

        async def handle(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                value = json.loads(message.data)
                if 'id' not in value:
                    continue
                method, params = value['method'], value['params']
                if method == 'initialize':
                    result = {}
                elif method == 'thread/read':
                    result = {'thread': {'status': {'type': state['status']}}}
                elif method == 'thread/turns/list':
                    result = {'data': [{'id': 'turn-live', 'status': 'inProgress'}]}
                elif method == 'turn/start':
                    state['starts'] += 1
                    state['msg_ids'].append(params['clientUserMessageId'])
                    state['status'] = 'active'
                    await ws.send_json({'id': value['id'], 'error': {'code': -1, 'message': 'already active'}})
                    continue
                elif method == 'turn/steer':
                    state['steers'] += 1
                    state['msg_ids'].append(params['clientUserMessageId'])
                    result = {'turnId': 'turn-live'}
                else:
                    self.fail('Unexpected method: ' + method)
                await ws.send_json({'id': value['id'], 'result': result})
            return ws

        app = web.Application()
        app.router.add_get('/', handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.UnixSite(runner, str(sock)).start()

        receipt = await steer('thread', 'race msg 2', 'evt-race-2', socket=sock, start_if_idle=True)
        self.assertEqual(receipt['mode'], 'steer')
        self.assertEqual(receipt['turnId'], 'turn-live')
        self.assertEqual((state['starts'], state['steers']), (1, 1))
        self.assertEqual(len(set(state['msg_ids'])), 1)
