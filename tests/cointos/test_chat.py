"""Exercise operator chat with the synthetic scheduler and real HTTP tool routes."""
import unittest
from types import SimpleNamespace

from aiohttp import web

from cointos import chat, context
from tests.cointos import test_nested_ephemera as fixtures


class Chat(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.NestedEphemera.asyncSetUp
    post = fixtures.NestedEphemera.post
    get = fixtures.NestedEphemera.get
    spawn = fixtures.NestedEphemera.spawn
    actor_headers = fixtures.NestedEphemera.actor_headers
    child_headers = fixtures.NestedEphemera.child_headers

    async def test_operator_boundaries(self):
        for suffix in ('', '/agents', '/messages?to=planner'):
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
