import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cointos import expiry, storage as dbs, tool_results
from cointos_scheduler import service as scheduler, store


def test_origin_deadline_restart_and_cleanup(tmp_path):
    root = dbs.initialize(tmp_path/'upper')
    lower = store.initialize(tmp_path/'lower')
    service = {'root':root, 'config':{'ephemeral_retention_seconds':10}}
    runtime = {'root':lower, 'token':'test', 'children':{}, 'config':{'backends':{}}}

    async def call(svc, action, body):
        req = SimpleNamespace(app={'service':runtime}, path='/'+action, method='POST',
                              headers={'Authorization':'Bearer test'}, can_read_body=True,
                              json=AsyncMock(return_value=body))
        response = await scheduler.handle(req)
        assert response.status == 200, response.text
        return json.loads(response.text)

    with dbs.transaction(root) as db:
        for i in ('old','new','keep'):
            dbs.put(db,'ephemera',i,{'id':i,'origin':'old' if i=='new' else i,
                                    'created_at':19 if i=='keep' else 1,'state':'complete'})
            dbs.put(db,'actors',i,{'execution':i})
        dbs.put(db,'identities','parent',{'id':'parent'})
        dbs.put(db,'streams','agent.lifecycle.old',{'id':'agent.lifecycle.old'})
        for i in ('messages.old','exhaustion.old','job.lifecycle.old'):
            dbs.put(db,'subscriptions',i,{'id':i,'target':'parent','enabled':False})
        dbs.put(db,'control_intents','cmd',{'execution':'new'})
        dbs.put(db,'tool_waits','wait:new:1',{})
        dbs.put(db,'sources','timer',{'owner':'old'})
        dbs.put(db,'cursors','timer',{})
        dbs.put(db,'event_labels','evt',{})
        db.execute("INSERT INTO events(id,stream,payload,at) VALUES('evt','agent.lifecycle.old','{}',2)")
        db.execute("INSERT INTO deliveries VALUES('d','evt','parent','job.lifecycle.old','pending','r',NULL)")
        db.execute("INSERT INTO delivery_acks(delivery) VALUES('d')")
        dbs.put(db,'effects',dbs.digest(['d',0]),{})
    with store.transaction(lower) as db:
        for i in ('old','new'):
            store.put(db,'instances',i,{'id':i,'created_at':1,'backend':'test',
                **({'completion_mode':'turn','state':'stopped','pid':99999999,'process_started':1} if i=='old' else {'lifetime':'job','state':'paused'})})
            store.put(db,'contexts',i,{'id':i})
        store.put(db,'requests','req',{'instance':'new'})
        db.execute("INSERT INTO events(owner,kind,body,at) VALUES('new','output','{}',10)")
    folders = (root/'ephemera/old', lower/'instances/new')
    for folder in folders:
        folder.mkdir(parents=True)
    parent = root/'identities/parent'
    (parent/'events').mkdir(parents=True)
    (parent/'events/evt.json').touch()
    (parent/'context').mkdir()
    (parent/'context/window.json').write_text('{"events":["evt","unrelated"]}')
    assert asyncio.run(expiry.prune(service,call,19.99)) == 0

    async def fail(svc,action,body):
        if action == 'expiry/purge':
            raise OSError()
        return await call(svc,action,body)
    assert asyncio.run(expiry.prune(service,fail,20)) == 1
    assert asyncio.run(expiry.prune(service,call,20)) == 0
    with dbs.transaction(root) as db:
        for table in ('events','deliveries','delivery_acks'):
            assert not db.execute('SELECT 1 FROM '+table).fetchone()
        assert {r[0] for r in db.execute('SELECT id FROM objects')} == {'keep','parent'}
    with store.transaction(lower) as db:
        assert not db.execute('SELECT 1 FROM records').fetchone()
        assert not db.execute('SELECT 1 FROM events').fetchone()
    assert not any(f.exists() for f in folders)
    assert not (parent/'events/evt.json').exists()
    assert json.loads((parent/'context/window.json').read_text())['events'] == ['unrelated']


def test_activity_race_and_external_expiry(tmp_path):
    assert expiry.seconds({}) == 86400
    for value in (False,0,-1,float('nan'),None):
        with pytest.raises(ValueError):
            expiry.seconds({'ephemeral_retention_seconds':value})
    root = dbs.initialize(tmp_path)
    with dbs.transaction(root) as db:
        dbs.put(db,'ephemera','external',{'id':'external','driver':'external','created_at':1})
    groups = expiry.scan(root,10)
    expiry.touch(root,'external')
    assert expiry.claim(root,10,groups)==0
    with dbs.transaction(root) as db:
        dbs.put(db,'ephemeral_activity','external',11)
    svc = {'root':root,'config':{}}
    assert asyncio.run(expiry.prune(svc,None,86410)) == 0
    assert asyncio.run(expiry.prune(svc,None,86411)) == 1


def test_large_directory_has_lossless_expansion():
    rows = [{'id':f'job.lifecycle.{i}','stream':f'agent.lifecycle.{i}','enabled':i%2==0}
            for i in range(2000)]
    rows.append({'id':'work','stream':'work','condition':'x'*100000})
    def view(**args):
        return tool_results.directory_view('list_subscriptions',rows,args)
    summary = view()
    assert summary[-1]['summary']=={'lifecycle':1000,'disabled_lifecycle':1000}
    assert summary[0]=={'id':'work','stream':'work','has_condition':True}
    assert view(detail=True)==rows
    assert view(stream='agent.lifecycle.19')==[rows[19]]
    assert view(enabled=False,detail=True)==rows[1:2000:2]


def test_retired_persistent_sessions_age_from_last_stop(tmp_path, monkeypatch):
    import time
    import fcntl
    root = dbs.initialize(tmp_path/'upper')
    lower = store.initialize(tmp_path/'lower')
    now = time.time()
    cutoff = now - 14 * 86400
    monkeypatch.setattr(time, 'time', lambda: now)
    service = {'root': root}
    runtime = {'root': lower, 'token': 'test'}
    async def call(svc, action, body):
        req = SimpleNamespace(app={'service':runtime}, path='/'+action, method='POST',
                              headers={'Authorization':'Bearer test'}, can_read_body=True,
                              json=AsyncMock(return_value=body))
        response = await scheduler.handle(req)
        assert response.status == 200, response.text
        return json.loads(response.text)

    names = ('current','old','legacy','recent','busy','live','job','unknown','fresh_retirement')
    with dbs.transaction(root) as db, store.transaction(lower) as low:
        dbs.put(db, 'identities', 'parent', {'id':'parent','instance':'current'})
        dbs.put(db,'actors','reserved',{'identity':'parent','execution':'reserved','ephemeral':False})
        for key in names:
            dbs.put(db,'actors',key,{'identity':'parent','execution':key,'ephemeral':False})
            store.put(low,'instances',key,{'id':key,'state':'idle' if key=='live' else 'stopped',
                'lifetime':{'job':'job','legacy':None}.get(key,'persistent')})
            (lower/'instances'/key).mkdir(parents=True)
            if key != 'unknown':
                low.execute("INSERT INTO events(owner,kind,body,at) VALUES(?,'instance.stop','{}',?)",
                            (key, cutoff))
        low.execute("INSERT INTO events(owner,kind,body,at) VALUES('recent','instance.stop','{}',?)",
                    (cutoff+1,))
        path = root/'identities/parent/previous/old.json'
        path.parent.mkdir(parents=True)
        path.write_text('{}')
        for key in ('old','fresh_retirement'):
            dbs.put(db,'previous_transcripts',key,{'identity':'parent','kind':'persistent','execution':key,
                'retired_at':cutoff + int(key!='old'),'path':str(path)})
    with (lower/'instances/busy/owner.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert asyncio.run(expiry.prune_retired(service,call)) == 2
        assert asyncio.run(expiry.prune_retired(service,call)) == 0
    assert not path.exists()
    with dbs.transaction(root) as db, store.transaction(lower) as low:
        assert dbs.get(db,'actors','reserved')
        for key in names:
            keep = key not in ('old','legacy')
            assert bool(dbs.get(db,'actors',key)) == keep
            assert bool(store.get(low,'instances',key)) == keep
            assert (lower/'instances'/key).exists() == keep
