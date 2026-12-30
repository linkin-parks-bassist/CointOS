"""Real HTTP handlers without a configured Telegram source."""
import asyncio
from types import SimpleNamespace
import json
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from cointos import chat, service, storage, sudo_auth, sudo_host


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
            storage.put(db, 'identities', 'cointelamateur', {'id': 'cointelamateur', 'state': 'active'})
        app = web.Application()
        app['service'] = state
        app.router.add_route('*', '/{tail:.*}', service.handle)
        with patch('cointos.telegram.api.request') as telegram:
            async with TestClient(TestServer(app)) as client:
                dashboard = '/dashboard/authenticate'
                auth = {'Cookie': 'agent_dashboard=test', 'Origin': str(client.make_url('/')).rstrip('/')}
                assert (await client.get(dashboard)).status == 401
                assert (await client.post('/sudo/request', headers=auth, json=BODY)).status == 401
                for channel in ('dashboard', 'android'):
                    waiter = asyncio.ensure_future(client.post('/sudo/request', json=BODY,
                                                               headers={'Authorization': 'Bearer generated'}))
                    async with asyncio.timeout(2):
                        while not (listing := await (await client.get(dashboard, headers=auth)).json()):
                            await asyncio.sleep(.01)
                        while len(chat.inbox(tmp_path, 0, 0)['messages']) < (1 if channel == 'dashboard' else 2):
                            await asyncio.sleep(.01)
                    alert = chat.inbox(tmp_path, 0, 0)['messages'][-1]['text']
                    assert 'Review root access' in alert and 'Check uid' not in alert and '/usr/bin/id' not in alert
                    assert listing[0]['command'] == '/usr/bin/id -u' and listing[0]['reason'] == 'Check uid'
                    assert len(listing) == 1 and 'code' not in listing[0]
                    decision = {'id': listing[0]['id'], 'approve': False}
                    assert (await client.post(dashboard, headers={**auth, 'Origin': 'https://wrong.invalid'},
                                              json=decision)).status == 403
                    assert not waiter.done()
                    if channel == 'android':
                        decision['approve'] = True
                        route = ['dashboard', 'chat', 'authenticate']
                        with pytest.raises(web.HTTPNotFound):
                            await service._chat(SimpleNamespace(method='GET'), state, route, {})
                        listing = await service._chat(SimpleNamespace(method='GET', query={}), state, route, {}, paired=True)
                        assert json.loads(listing.text)[0]['id'] == decision['id']
                        reply = await service._chat(SimpleNamespace(method='POST'), state, route, decision, paired=True)
                        assert json.loads(reply.text)['result'] == 'Approved'
                    else:
                        reply = await client.post(dashboard, headers=auth, json=decision)
                        assert (await reply.json())['result'] == 'Denied'
                    assert await (await asyncio.wait_for(waiter, 2)).json() == {'approved': channel == 'android'}
                    telegram.assert_not_called()
                    status = await (await client.get(dashboard + '?receipts=1', headers=auth)).json()
                    assert not status['pending'] and channel in status['receipts'][decision['id']].lower()
                    replay = await client.post(dashboard, headers=auth, json=decision)
                    assert 'Expired' in (await replay.json())['result']
    asyncio.run(run())


def test_expiry_restart_races_and_delivery_failure(tmp_path):
    async def run():
        approvals = sudo_auth.Approvals()
        root = storage.initialize(tmp_path)
        with storage.transaction(root) as db:
            storage.put(db, 'identities', 'cointelamateur', {'id': 'cointelamateur'})
        with patch.object(service, '_hub_send', side_effect=ValueError('offline')) as send:
            task = asyncio.create_task(approvals.request(BODY, lambda: sudo_auth.notify_hub({'root': root})))
            await asyncio.sleep(0)
            send.assert_awaited_once()
            key = approvals.listing()[0]['id']
            assert 'Expired' in sudo_auth.Approvals().decide(key, True)
            assert approvals.decide(key, False) == 'Denied'
            assert 'Expired' in approvals.decide(key, True)
            assert not await task
            with patch.object(sudo_auth, 'TTL', 0), pytest.raises(ValueError, match='expired'):
                await approvals.request(BODY)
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
