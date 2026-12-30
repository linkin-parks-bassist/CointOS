"""Paired Hub chat excludes inter-agent traffic while keeping user conversations and transcripts."""
import asyncio
import json
import struct
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cointos import chat, hub_channel as channel, service, storage


def _seed_agents(root):
    with storage.transaction(root) as db:
        storage.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
        storage.put(db, 'streams', 'user.messages', {'id': 'user.messages'})
        storage.put(db, 'streams', 'tg.in', {'id': 'tg.in'})
        chat.ensure_mailbox(db)
        storage.put(db, 'identities', 'coin', dict(id='coin', name='Coin', state='active'))
        storage.put(db, 'identities', 'peer', dict(id='peer', name='Peer', state='active'))
        storage.put(db, 'ephemera', 'worker', dict(id='worker', name='Worker', state='active', parent='coin'))
        storage.put(db, 'ephemera', 'worker_v2', dict(id='worker_v2', name='Worker', state='active',
                                                      parent='coin', origin='worker'))
        storage.put(db, 'subscriptions', 'coin.tg', dict(id='coin.tg', stream='tg.in', target='coin'))


def test_paired_messages_exclude_inter_agent_and_preserve_user_window(tmp_path):
    root = storage.initialize(tmp_path)
    state = dict(root=root, config={})
    _seed_agents(root)

    # User -> coin (Hub)
    service.publish(state, dict(stream='agent.messages', type='message.sent',
                                payload=dict(to='coin', text='Hey Coin from Hub')), chat.ADDRESS)
    # User -> coin (Telegram bound)
    tg_ev = service.publish(state, dict(stream='tg.in', type='telegram.message',
                                        payload=dict(route='bound', message=dict(message_id=7, text='Hey Coin from TG'))),
                            'source:tg')
    with storage.transaction(root) as db:
        storage.put(db, 'telegram_reply_state', 'coin:7', dict(event_id=tg_ev['id']))
    # Coin -> user (Telegram)
    service.publish(state, dict(stream='user.messages', type='message.sent',
                                payload=dict(to='user', text='Reply on Telegram')), 'coin')
    # Coin -> user (Hub mailbox)
    service.publish(state, dict(stream=chat.STREAM, type='message.sent',
                                payload=dict(to=chat.ADDRESS, text='Reply on Hub')), 'coin')

    # Flood >100 inter-agent messages involving coin, peer, and worker.
    with storage.transaction(root) as db:
        for i in range(110):
            service.publish_tx(db, 'agent.messages', 'message.sent',
                               dict(to='worker', text=f'delegate-{i}'), 'coin', f'del-{i}')
            service.publish_tx(db, 'agent.messages', 'message.sent',
                               dict(to='coin', text=f'report-{i}'), 'worker', f'rep-{i}')
        service.publish_tx(db, 'agent.messages', 'message.sent',
                           dict(to='peer', text='peer-chatter'), 'coin', 'peer-1')
        service.publish_tx(db, 'agent.messages', 'message.sent',
                           dict(to='coin', text='peer-reply'), 'peer', 'peer-2')
        # Ephemera successor replies directly to user via Hub mailbox.
        service.publish_tx(db, chat.STREAM, 'message.sent',
                           dict(to=chat.ADDRESS, text='Worker v2 user update'), 'worker_v2', 'w2-u')

    async def get_paired(target):
        req = SimpleNamespace(method='GET', query={'to': target})
        resp = await service._chat(req, state, ['dashboard', 'chat', 'messages'], {}, paired=True)
        return json.loads(resp.body)

    coin_msgs = asyncio.run(get_paired('coin'))
    assert [m['text'] for m in coin_msgs] == [
        'Hey Coin from Hub',
        'Hey Coin from TG',
        'Reply on Telegram',
        'Reply on Hub',
    ]

    # Peer only had inter-agent chatter with coin -> paired chat is completely empty.
    peer_msgs = asyncio.run(get_paired('peer'))
    assert peer_msgs == []

    # Worker had 220 inter-agent messages + 1 successor reply to user -> only the user reply shows.
    worker_msgs = asyncio.run(get_paired('worker'))
    assert [m['text'] for m in worker_msgs] == ['Worker v2 user update']


def test_paired_stream_skips_inter_agent_and_delivers_user_replies(tmp_path):
    root = storage.initialize(tmp_path)
    state = dict(root=root, config={})
    _seed_agents(root)
    # Seed inter-agent chatter before connecting.
    service.publish(state, dict(stream='agent.messages', type='message.sent',
                                payload=dict(to='peer', text='secret-agent-talk')), 'coin')
    service.publish(state, dict(stream='agent.messages', type='message.sent',
                                payload=dict(to='coin', text='secret-peer-reply')), 'peer')

    app = web.Application()
    app['service'] = state
    app.router.add_route('*', '/{path:.*}', service.handle)
    path = '/dashboard/chat/paired'

    async def run():
        async with TestClient(TestServer(app)) as client:
            with patch.object(chat, 'preview', return_value=True):
                hello = await (await client.get(path, headers={'X-Hub-Channel': 'session'})).read()
                challenge, session = hello[:32], hello[32:]
                cipher = AESGCM(session)
                header = b'{"method":"GET","route":"stream?to=coin"}'
                first = channel.seal(cipher, b'header' + challenge, 0, header)
                binding = challenge + first[4:16]
                payload = challenge + first + channel.seal(cipher, b'body' + binding, 1, b'')
                response = await client.post(path, data=payload)
                assert response.status == 200
                aad = b'reply' + binding
                _, status = await channel.read_record(response.content, cipher, aad, 0)
                assert struct.unpack('>I', status) == (200,)
                index = 1

                async def next_frame():
                    nonlocal index
                    data = bytearray()
                    async with asyncio.timeout(1.5):
                        while not data.endswith(b'\n\n'):
                            _, chunk = await channel.read_record(response.content, cipher, aad, index)
                            index += 1
                            data.extend(chunk)
                    return json.loads(data.removeprefix(b'data: '))

                initial = await next_frame()
                assert initial == {'reset': True, 'messages': []}

                # Publish live inter-agent message followed by a user-visible reply.
                service.publish(state, dict(stream='agent.messages', type='message.sent',
                                            payload=dict(to='worker', text='live-inter-agent')), 'coin')
                service.publish(state, dict(stream=chat.STREAM, type='message.sent',
                                            payload=dict(to=chat.ADDRESS, text='live-user-reply')), 'coin')
                delta = await next_frame()
                assert [m['text'] for m in delta['messages']] == ['live-user-reply']
                response.close()

    asyncio.run(run())


def test_paired_transcript_still_returns_inter_agent_turns(tmp_path):
    root = storage.initialize(tmp_path)
    state = dict(root=root, config={})
    _seed_agents(root)
    transcript_payload = {
        'messages': [
            {
                'info': {'role': 'user', 'time': {'created': 1700000000000}},
                'parts': [{'type': 'text', 'text': '[#1 2026-12-31T01:00:00+11:00 agent.messages message.sent @coin] Handle the audit.'}],
            },
            {
                'info': {'role': 'assistant', 'time': {'created': 1700000005000}},
                'parts': [
                    {'type': 'tool', 'tool': 'send_message', 'state': {'status': 'completed', 'title': 'send_message',
                                                                       'input': {'to': 'coin', 'text': 'Audit complete.'},
                                                                       'output': '{"accepted": true}'}},
                ],
            },
        ]
    }

    async def fake_runtime(_service, _route):
        return transcript_payload

    async def run():
        with patch.object(service, 'runtime', side_effect=fake_runtime):
            req = SimpleNamespace(method='GET', query={'to': 'peer', 'full': '1'})
            resp = await service._chat(req, state, ['dashboard', 'chat', 'transcript'], {}, paired=True)
            data = json.loads(resp.body)
            assert any('Handle the audit.' in p.get('text', '')
                       for m in data['messages'] for p in m['parts'])
            assert any(p.get('name') == 'send_message'
                       for m in data['messages'] for p in m['parts'])

    asyncio.run(run())
