"""Exercise operator chat with the synthetic scheduler and real HTTP tool routes."""
import asyncio
import json
import unittest
import tempfile
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from aiohttp import web, ClientSession, UnixConnector

from cointos import chat, context, service, storage
from tests.cointos import test_nested_ephemera as fixtures

pytestmark = pytest.mark.usefixtures('event_connections')


class Chat(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.NestedEphemera.asyncSetUp
    post = fixtures.NestedEphemera.post
    get = fixtures.NestedEphemera.get
    spawn = fixtures.NestedEphemera.spawn
    actor_headers = fixtures.NestedEphemera.actor_headers
    child_headers = fixtures.NestedEphemera.child_headers

    async def test_operator_boundaries(self):
        for suffix in ('', '/agents', '/overview', '/messages?to=planner', '/stream?to=planner'):
            async with self.http.get(self.url + '/dashboard/chat' + suffix) as response:
                self.assertEqual(response.status, 401)
        self.app['service']['config']['dashboard_local_controls'] = True
        async with self.http.get(self.url + '/dashboard/chat') as response:
            self.assertEqual(response.status, 200)
            self.assertIn('Agent chat', await response.text())
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        async with self.http.post(self.url + '/dashboard/chat/messages', json={},
                                  headers={'Origin': 'https://elsewhere.invalid'}) as response:
            self.assertEqual(response.status, 403)
        with self.assertRaises(web.HTTPForbidden):
            chat.restrict(SimpleNamespace(remote='192.0.2.1', host='localhost', method='GET'))
        with self.assertRaises(web.HTTPForbidden):
            chat.restrict(SimpleNamespace(remote='127.0.0.1', host='other.invalid', method='GET'))

    async def test_preview_is_chat_only(self):
        state = self.app['service']
        state['config']['chat_preview'] = {'host': 'host.example', 'login': 'owner@example.org'}
        app = web.Application()
        app['service'] = state
        app.router.add_route('*', '/{path:.*}', service.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        headers = {'Tailscale-User-Login': 'owner@example.org', 'X-Forwarded-Host': 'host.example',
                   'X-Forwarded-Proto': 'https'}
        path = '/dashboard/chat'
        async with self.http.get(self.url + path, headers=headers) as response:
            self.assertEqual(response.status, 401)
        with tempfile.TemporaryDirectory(dir='.') as directory:
            sock = directory + '/chat.sock'
            await web.UnixSite(runner, sock).start()
            async with ClientSession('http://localhost', connector=UnixConnector(path=sock)) as client:
                self.assertEqual((await client.get(path, headers=headers)).status, 403)
                with patch.object(chat, 'tailscaled_peer', return_value=True):
                    for route in ('/', '/dashboard', '/dashboard/data', '/health', '/identities'):
                        self.assertEqual((await client.get(route, headers=headers)).status, 404)
                    for change in ({'Tailscale-User-Login': 'other@example.org'}, {'X-Forwarded-Proto': 'http'},
                                   {'X-Forwarded-Host': 'wrong'}, {'Tailscale-Funnel-Request': '?1'}):
                        self.assertEqual((await client.get(path, headers=headers | change)).status, 403)
                    for suffix in ('', '/agents', *('/' + name for name in chat.ASSETS)):
                        self.assertEqual((await client.get(path + suffix, headers=headers)).status, 200)
                    timer = dict(id='daily', label='Daily', next_due=123)
                    agent = dict(id='planner', actual_phase='idle', desired_phase='running')
                    view = dict(can_control=True, identities=[dict(agent, station_grants=['private'])],
                                schedules=[dict(timer, enabled=True, finished=False, extra='private'),
                                           dict(timer, enabled=False), dict(timer, enabled=True, finished=True)])
                    with patch.object(service.dashboard, 'snapshot', return_value=view):
                        response = await client.get(path + '/overview', headers=headers)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                        self.assertEqual(await response.json(), {'identities': [agent], 'schedules': [timer]})
                        denied = await client.get(path + '/overview', headers=headers | {'Tailscale-User-Login': 'other'})
                        self.assertEqual(denied.status, 403)
                    with self.subTest('preview stream'):
                        route = path + '/stream?to=planner'
                        self.assertEqual((await client.get(route, headers=headers | {
                            'Tailscale-User-Login': 'other@example.org'})).status, 403)
                        async with client.get(route, headers=headers) as stream:
                            self.assertTrue((await self.frame(stream))['reset'])
                    body = {'id': 'preview-test', 'to': 'planner', 'text': 'Test'}
                    for origin, status in [('https://wrong', 403), ('https://host.example', 200)]:
                        result = await client.post(path + '/messages', headers=headers | {'Origin': origin}, json=body)
                        self.assertEqual(result.status, status)

    async def frame(self, stream):
        self.assertEqual(stream.content_type, 'text/event-stream')
        self.assertEqual(stream.headers['Cache-Control'], 'no-store')
        line = await asyncio.wait_for(stream.content.readuntil(b'\n\n'), 2)
        return json.loads(line.removeprefix(b'data: '))

    async def test_live_unified_thread_and_reconnect(self):
        state = self.app['service']
        with storage.transaction(state['root']) as db:
            storage.put(db, 'subscriptions', 'planner.telegram', {
                'id': 'planner.telegram', 'stream': 'files', 'target': 'planner'})
        url = self.url + '/dashboard/chat/stream?to=planner'
        async with self.http.get(url, headers=self.headers) as live:
            self.assertEqual((await self.frame(live))['messages'], [])
            job = await self.spawn()
            roster = (await self.frame(live))['agents']
            child = next(a for a in roster if a['id'] == job['id'])
            self.assertEqual(child['title'], 'Generated nested job')
            self.assertFalse(child['archived'])
            for route in ('unbound', 'bound'):
                service.publish(state, {'stream': 'files', 'type': 'telegram.message',
                    'payload': {'route': route, 'message': {'message_id': 23, 'text': route}}},
                    'source:fixture')
            incoming, = (await self.frame(live))['messages']
            self.assertTrue(incoming['mine'])
            self.assertEqual(incoming['text'], 'bound')
            self.assertEqual(await self.get('/dashboard/chat/messages?to=librarian'), [])
            await self.post('/tools/reply', {'message_ids': [23], 'text': 'Reply'}, self.actor_headers('planner'))
            reply, = (await self.frame(live))['messages']
            self.assertTrue(reply['to_chat'])
            self.assertFalse(reply['mine'])
            await self.post('/dashboard/chat/messages', {'id': 'web', 'to': 'planner', 'text': 'Web'},
                            {'Origin': self.url, **self.headers})
            web_message, = (await self.frame(live))['messages']
            self.assertEqual(web_message['publisher'], incoming['publisher'])
        async with self.http.get(url, headers=self.headers) as resumed:
            snapshot = await self.frame(resumed)
            self.assertTrue(snapshot['reset'])
            self.assertEqual(snapshot['messages'], [incoming, reply, web_message])
            await self.post('/tools/complete_job', {'result': 'Done'}, self.child_headers(job))
            await self.post('/tick', {})
            roster = (await self.frame(resumed))['agents']
            self.assertTrue(next(a for a in roster if a['id'] == job['id'])['archived'])

    async def test_tree_and_bidirectional_chat(self):
        first = await self.spawn()
        second = await self.spawn(first, 'second')
        rows = await self.get('/dashboard/chat/agents')
        parents = {row['id']: row['parent'] for row in rows}
        self.assertIsNone(parents['librarian'])
        self.assertEqual(parents[first['id']], 'librarian')
        self.assertEqual(parents[second['id']], first['id'])
        self.assertNotIn('options', rows[-1])
        self.app['service']['config']['dashboard_local_controls'] = True
        for address, headers in [('planner', self.actor_headers('planner')), (second['id'], self.child_headers(second))]:
            path = '/dashboard/chat/messages'
            body = {'id': 'chat-' + address, 'text': 'Hello ' + address, 'to': address}
            origin = {'Origin': self.url}
            sent = await self.post(path, body, origin)
            self.assertEqual(sent, await self.post(path, body, origin))
            await self.post(path, dict(body, text='different'), origin, status=400)
            inbox = await self.post('/tools/inbox', {}, headers)
            self.assertEqual([e['id'] for e in inbox], [sent['id']])
            self.assertEqual(inbox[0]['publisher'], chat.ADDRESS)
            self.assertIn('send_message(to="mailbox:dashboard-chat"', context.brief(inbox[0], 'fixture'))
            await self.post('/tools/send_message', {'to': chat.ADDRESS, 'text': 'Hi', 'reply_to': sent['id']}, headers)
            history = await self.get(path + '?to=' + address)
            self.assertEqual([row['text'] for row in history], [body['text'], 'Hi'])
            self.assertEqual([row['mine'] for row in history], [True, False])
            self.assertEqual(await self.get(path + '?to=' + address + '&after=' + str(history[0]['seq'])), history[1:])
        self.assertEqual(await self.get('/dashboard/chat/messages?to=librarian'), [])
        self.assertEqual(await self.get('/events?stream=user.messages'), [])
        await self.post(path, dict(body, to='missing'), origin, status=400)
        await self.post(path, dict(body, text='   '), origin, status=400)

    async def test_retry_and_thread_across_job_replacement(self):
        first = await self.spawn()
        old = first['id']
        self.app['service']['config']['dashboard_local_controls'] = True
        path = '/dashboard/chat/messages'
        origin = {'Origin': self.url}
        body = {'to': old, 'text': 'Before replacement', 'id': 'original'}
        receipt = await self.post(path, body, origin)
        await self.post('/tools/complete_job', {'result': 'Done'}, self.child_headers(first))
        await self.post('/tick', {})
        self.transcripts[old] = {'format': 'opencode.projected.v1', 'data': {'info': {'id': 'ses_demo'},
            'messages': [{'id': 'msg_1', 'type': 'user', 'text': 'Original task'}]}}
        revived = await self.post('/tools/revive_ephemeral', {'id': old, 'operation': 'again'},
                                  self.actor_headers('librarian'))
        self.assertNotEqual(old, revived['id'])
        self.assertEqual(receipt, await self.post(path, body, origin))
        await self.post(path, dict(body, text='After replacement', id='next'), origin)
        messages = await self.get(path + '?to=' + old)
        self.assertEqual([row['recipient'] for row in messages], [old, revived['id']])
        agents = await self.get('/dashboard/chat/agents')
        self.assertEqual([a['id'] for a in agents if a['parent'] == 'librarian'], [old])
