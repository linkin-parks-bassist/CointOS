import asyncio
import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from cointos import hub_channel, hub_settings, service, storage
from cointos_scheduler import service as scheduler, store, throughput


@pytest.fixture
def pair(tmp_path, monkeypatch):
    state = dict(root=storage.initialize(tmp_path/'controller'), token='admin',
                 config={}, delivery_lock=asyncio.Lock())
    lower = dict(root=store.initialize(tmp_path/'runtime'), token='runtime', children={},
                 config={'backends': {}}, throughput=throughput.Meter())

    async def runtime(_, action, body):
        request = SimpleNamespace(app={'service': lower}, path='/'+action, method='POST',
                                  headers={'Authorization': 'Bearer runtime'}, can_read_body=True,
                                  json=AsyncMock(return_value=body))
        response = await scheduler.handle(request)
        assert response.status == 200, response.text
        return json.loads(response.text)

    monkeypatch.setattr(service, 'runtime', runtime)
    with storage.transaction(state['root']) as db:
        for name in ('reader', 'keep'):
            storage.put(db, 'identities', name, dict(id=name, instance=name+'1', state='active'))
        for name, origin in [('first', 'first'), ('next', 'first'), ('nested', 'nested')]:
            storage.put(db, 'ephemera', name, dict(id=name, origin=origin, parent='reader',
                        parent_job='first' if name == 'nested' else None,
                        successor='next' if name == 'first' else None, state='running'))
        storage.put(db, 'actors', 'older', dict(identity='reader', execution='older', ephemeral=False))
        storage.put(db, 'previous_transcripts', 'older', dict(identity='reader', kind='persistent'))
        storage.put(db, 'control_intents', 'cmd', dict(execution='reader1'))
        storage.put(db, 'subscriptions', 'messages.reader', dict(id='messages.reader', target='reader'))
        for event, publisher, recipient in [('in', 'keep', 'reader'), ('out', 'next', 'keep'),
                                            ('saved', 'keep', 'keep')]:
            db.execute("INSERT INTO events(id,stream,publisher,payload) VALUES(?,'agent.messages',?,?)",
                       (event, publisher, json.dumps({'to': recipient, 'text': 'private'})))
            db.execute("INSERT INTO deliveries(id,target,event,status) VALUES(?,?,?,'pending')",
                       (event, recipient, event))
            db.execute("INSERT INTO delivery_acks(delivery) VALUES(?)", (event,))
    with store.transaction(lower['root']) as db:
        for name in ('reader1', 'older', 'first', 'next', 'nested', 'keep1'):
            store.put(db, 'instances', name, dict(id=name, state='active', backend='test',
                      backend_location='local', lifetime='persistent' if name in ('older','reader1','keep1') else 'job',
                      local_admission='benched' if name == 'keep1' else 'active'))
            store.put(db, 'requests', 'r'+name, dict(id='r'+name, instance=name, state='running'))
            store.put(db, 'transcripts', name, {'text': 'private'})
            store.emit(db, name, 'output', {})
            (lower['root']/'instances'/name).mkdir(parents=True)
    return state, lower


def test_slice_changes_and_bench_use_live_scheduler(pair):
    state, lower = pair

    async def sample(name):
        async def chunks(_):
            if False:
                yield b''
        response = await hub_channel.dispatch(state, service._chat,
            dict(method='GET', route='status?to='+name), SimpleNamespace(iter_chunked=chunks))
        return json.loads(response.body)

    meter = lower['throughput']
    meter.set_phase('next', 'prefill')
    assert asyncio.run(sample('first')) == dict(phase='running', on_engine=True, engine_phase='prefill')
    assert asyncio.run(sample('keep')) == dict(phase='benched', on_engine=False, engine_phase=None)
    meter.set_phase('reader1', 'decode')
    assert asyncio.run(sample('first')) == dict(phase='running', on_engine=False, engine_phase=None)
    assert asyncio.run(sample('reader')) == dict(phase='running', on_engine=True, engine_phase='decode')


def test_wipe_controller_and_scheduler_with_replay(pair):
    state, lower = pair
    root = state['root']
    for folder in ('identities/reader', 'ephemera/first', 'ephemera/nested'):
        (root/folder).mkdir(parents=True)
    body = {'id': 'delete-reader', 'action': 'wipe'}
    assert asyncio.run(hub_settings.apply(state, 'reader', body)) == {'accepted': True}
    with storage.transaction(root) as db:
        for table, key in [('events','id'), ('deliveries','id'), ('delivery_acks','delivery')]:
            assert [r[0] for r in db.execute(f'SELECT {key} FROM {table}')] == ['saved']
        assert not db.execute("SELECT 1 FROM objects WHERE kind NOT IN ('wipe_receipts','backend_policies','identities')").fetchone()
        assert [r['id'] for r in storage.objects(db, 'identities')] == ['keep']
        storage.put(db, 'identities', 'reader', dict(id='reader', instance='new'))
    assert asyncio.run(hub_settings.apply(state, 'reader', body))['accepted']
    with storage.transaction(root) as db:
        assert storage.require(db, 'identities', 'reader')['instance'] == 'new'
    with store.transaction(lower['root']) as db:
        assert {r[0] for r in db.execute('SELECT id FROM records')} == {'keep1', 'rkeep1'}
        assert {r[0] for r in db.execute('SELECT owner FROM events')} == {'keep1'}
    assert [p.name for p in (lower['root']/'instances').iterdir()] == ['keep1']
    assert not (root/'identities/reader').exists() and not list((root/'ephemera').iterdir())


def test_ephemeral_wipe_retries_retirement_without_removing_parent(pair):
    state, lower = pair
    lower['closing'] = True  # Suppress background KV retirement until restart.
    with store.transaction(lower['root']) as db:
        row = store.require(db, 'instances', 'next')
        store.put(db, 'instances', 'next', dict(row, retire_pending={'backend': 'test'}))
    body = {'id': 'delete-child', 'action': 'wipe'}
    with pytest.raises(web.HTTPServiceUnavailable):
        asyncio.run(hub_settings.apply(state, 'first', body))
    with store.transaction(lower['root']) as db:
        row = store.require(db, 'instances', 'next')
        row.pop('retire_pending')
        store.put(db, 'instances', 'next', row)
    assert asyncio.run(hub_settings.apply(state, 'first', body))['accepted']
    with storage.transaction(state['root']) as db:
        assert not storage.objects(db, 'ephemera')
        assert storage.require(db, 'identities', 'reader')['instance'] == 'reader1'
        assert storage.require(db, 'control_intents', 'cmd')['execution'] == 'reader1'


def test_admin_wipe_preserves_shared_folder_and_unrelated_events(pair):
    state, _ = pair
    root = state['root']
    folder = root/'identities/reader'
    folder.mkdir(parents=True)
    (folder/'shared').write_text('keep')
    with storage.transaction(root) as db:
        other = storage.require(db, 'identities', 'keep')
        storage.put(db, 'identities', 'keep', dict(other, personal_directory=str(folder)))
        db.execute("INSERT INTO events(id,stream,payload) VALUES('news','shared','{}')")
        db.execute("INSERT INTO deliveries(id,event,target,status) VALUES('delivery','news','reader','pending')")
        db.execute("INSERT INTO events(id,stream,payload) VALUES('tg','telegram','{}')")
        storage.put(db, 'telegram_reply_state', 'reader:10', dict(identity='reader', event_id='tg'))
        storage.put(db, 'context_controls', 'execution:first', dict(execution='next'))
    request = SimpleNamespace(app={'service':state}, method='POST', path='/identities/reader/wipe',
                              transport=SimpleNamespace(get_extra_info=lambda _: SimpleNamespace(family=socket.AF_INET)),
                              headers={}, can_read_body=True, json=AsyncMock(return_value={'id':'op'}))
    with pytest.raises(web.HTTPUnauthorized):
        asyncio.run(service.handle(request))
    request.headers['Authorization'] = 'Bearer admin'
    for operation in ('op', 'op', 'already-absent'):
        request.json.return_value = {'id': operation}
        response = asyncio.run(service.handle(request))
        assert response.status == 200 and json.loads(response.body) == {'accepted':True}
    assert (folder/'shared').read_text() == 'keep'
    with storage.transaction(root) as db:
        assert {r[0] for r in db.execute('SELECT id FROM events')} == {'saved', 'news'}
        assert {r[0] for r in db.execute('SELECT id FROM deliveries')} == {'saved'}
        assert not storage.objects(db, 'telegram_reply_state')
        assert not storage.objects(db, 'context_controls')
