"""Real HTTP handlers and source poller with generated Telegram updates."""
import asyncio
import io
import json
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from cointos import service, storage, sudo_auth, sudo_host


SOURCE = dict(id=sudo_auth.SOURCE, kind='plugin', module='cointos.health_telegram',
              bot='owner', stream='owner.inbox', allowed_users=[42], allowed_chats=[42],
              updates=['message', 'callback_query'])
BODY = {'cwd': '/generated', 'argv': ['/usr/bin/id', '-u'], 'agent': 'tester', 'reason': 'Check uid'}


def test_reason():
    for value in ('', ' ', None, 3, 'x\nApproved'):
        with pytest.raises(ValueError):
            sudo_auth.review(dict(BODY, reason=value))
    legacy = sudo_auth.review(dict(cwd='/', argv=['echo', 'two words']))
    assert "echo 'two words'" in legacy['text'] and 'No reason was given' in legacy['text']
    with pytest.raises(ValueError, match='reason'):
        sudo_host.main(['--remote', 'id'])


def test_phone_and_dashboard(tmp_path):
    async def run():
        state = dict(root=storage.initialize(tmp_path), token='generated', config={},
                     source_locks={}, dashboard_sessions={'test': 1e20})
        with storage.transaction(tmp_path) as db:
            storage.put(db, 'sources', SOURCE['id'], SOURCE)
        app = web.Application()
        app['service'] = state
        app.router.add_route('*', '/{tail:.*}', service.handle)
        sent = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def provider(token, method, params, timeout):
            loop.call_soon_threadsafe(sent.put_nowait, (method, params))
            return {'ok': True, 'result': {'message_id': 83}}

        async def update(data, actor=42, chat=42):
            event = {'id': 'callback', 'data': data, 'from': {'id': actor},
                     'message': {'message_id': 83, 'chat': {'id': chat}}}
            reply = {'ok': True, 'result': [{'update_id': 5, 'callback_query': event}]}
            with patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(reply).encode())):
                assert await service.poll_source(state, SOURCE) == {'offset': 6}

        with patch('cointos.telegram.credentials', return_value='generated'), \
                patch('cointos.telegram.api.request', side_effect=provider):
            async with TestClient(TestServer(app)) as client:
                dashboard = '/dashboard/authenticate'
                auth = {'Cookie': 'agent_dashboard=test', 'Origin': str(client.make_url('/')).rstrip('/')}
                assert (await client.get(dashboard)).status == 401
                assert (await client.post('/sudo/request', headers=auth, json=BODY)).status == 401
                for channel in ('telegram', 'dashboard', 'android'):
                    waiter = asyncio.ensure_future(client.post('/sudo/request', json=BODY,
                                                               headers={'Authorization': 'Bearer generated'}))
                    method, msg = await asyncio.wait_for(sent.get(), 2)
                    assert method == 'sendMessage' and msg['chat_id'] == 42
                    assert '/usr/bin/id' in msg['text']
                    assert 'tester' in msg['text'] and 'Check uid' in msg['text'] and 'code' not in msg['text']
                    buttons = msg['reply_markup']['inline_keyboard'][0]
                    assert buttons[0]['text'] == 'Approve'
                    listing = await (await client.get(dashboard, headers=auth)).json()
                    assert len(listing) == 1 and 'code' not in listing[0]
                    decision = {'id': listing[0]['id'], 'approve': False}
                    assert (await client.post(dashboard, headers={**auth, 'Origin': 'https://wrong.invalid'},
                                              json=decision)).status == 403
                    await update(buttons[0]['callback_data'], actor=77)
                    assert not waiter.done()
                    if channel == 'telegram':
                        await update(buttons[0]['callback_data'])
                    elif channel == 'android':
                        from types import SimpleNamespace
                        route = ['dashboard', 'chat', 'authenticate']
                        with pytest.raises(web.HTTPNotFound):
                            await service._chat(SimpleNamespace(method='GET'), state, route, {})
                        listing = await service._chat(SimpleNamespace(method='GET', query={}), state, route, {}, paired=True)
                        assert json.loads(listing.text)[0]['id'] == decision['id']
                        reply = await service._chat(SimpleNamespace(method='POST'), state, route, decision, paired=True)
                        assert json.loads(reply.text)['result'] == 'Denied'
                    else:
                        reply = await client.post(dashboard, headers=auth, json=decision)
                        assert (await reply.json())['result'] == 'Denied'
                    assert await (await asyncio.wait_for(waiter, 2)).json() == {'approved': channel == 'telegram'}
                    calls = dict([await asyncio.wait_for(sent.get(), 2) for _ in range(1 + (channel == 'telegram'))])
                    edit = calls['editMessageText']
                    assert edit['message_id'] == 83 and edit['reply_markup']['inline_keyboard'] == []
                    assert channel in edit['text'].lower() and 'UTC' in edit['text']
                    assert edit['text'].startswith('Approved by' if channel == 'telegram' else 'Denied by')
                    status = await (await client.get(dashboard + '?receipts=1', headers=auth)).json()
                    assert not status['pending'] and status['receipts'][decision['id']] == edit['text'].splitlines()[0]
                    if channel == 'telegram':
                        assert calls['answerCallbackQuery']['text'] == 'Approved'
                    replay = await client.post(dashboard, headers=auth, json=decision)
                    assert 'Expired' in (await replay.json())['result']
                with storage.transaction(tmp_path) as db:
                    assert not db.execute("SELECT 1 FROM events WHERE type='telegram.callback_query'").fetchone()
    asyncio.run(run())


def test_expiry_restart_races_and_delivery_failure():
    async def run():
        approvals = sudo_auth.Approvals()
        with patch.object(sudo_auth, 'send', return_value={'message_id': 1}):
            task = asyncio.create_task(approvals.request(SOURCE, BODY))
            await asyncio.sleep(0)
            key = approvals.listing()[0]['id']
            assert 'Expired' in sudo_auth.Approvals().decide(key, True)
            assert approvals.decide(key, False) == 'Denied'
            assert 'Expired' in approvals.decide(key, True)
            assert not await task
            with patch.object(sudo_auth, 'TTL', 0), pytest.raises(ValueError, match='expired'):
                await approvals.request(SOURCE, BODY)
        with patch('cointos.telegram.credentials', side_effect=RuntimeError('private')):
            with pytest.raises(ValueError, match='notification failed'):
                await approvals.request(SOURCE, BODY)
        assert not approvals.pending
    asyncio.run(run())


def test_host_runs_only_after_approval(monkeypatch):
    monkeypatch.delenv('SUDO_ASKPASS', raising=False)
    with patch.object(sudo_host, 'keyring') as keyring, patch.object(sudo_host, 'approved') as approved, \
            patch.object(sudo_host.os, 'execv') as execute:
        approved.side_effect = ValueError('denied')
        with pytest.raises(ValueError, match='denied'):
            sudo_host.main(['--remote', '--reason', 'Check uid', *BODY['argv']])
        execute.assert_not_called()
        approved.side_effect = None
        sudo_host.main(['--remote', '--reason', 'Check uid', *BODY['argv']])
        approved.assert_called_with(BODY['argv'], 'Check uid', agent=None)
        keyring.assert_called_with('check')
        execute.assert_called_once_with('/usr/bin/sudo', ['sudo', '-kA', '--', *BODY['argv']])
