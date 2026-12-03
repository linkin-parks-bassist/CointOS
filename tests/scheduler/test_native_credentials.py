"""Selected-account routing never gives workers the source administrator token."""
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest
from cointos_scheduler import native_credentials, worker


def fixture(tmp_path):
    source=tmp_path/'canonical.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE credential (id TEXT PRIMARY KEY,integration_id TEXT,label TEXT,value TEXT,connector_id TEXT,method_id TEXT,active INTEGER,time_created INTEGER,time_updated INTEGER)')
        db.execute('INSERT INTO credential VALUES (?,?,?,?,?,?,?,?,?)',('account','openai','Synthetic',json.dumps({
            'type':'oauth','methodID':'chatgpt-token-sharing','metadata':{'clientID':'client'}}),None,None,1,1,1))
    service_file=tmp_path/'service.json'
    service_file.write_text(json.dumps({'url':'http://127.0.0.1:1234','password':'SOURCE_SECRET'}))
    config={'native_credentials':{'service_file':str(service_file),'directory':str(tmp_path)},
            'backends':{'sol':{'mode':'opencode','provider':'openai','source_db':str(source)}}}
    instance={'id':'job','backend':'sol','station':{'directory':str(tmp_path)},
              'credential_sync':{'provider':'openai','source_db':str(source),'id':'account'}}
    return config,instance


def test_only_selected_account_can_resolve_and_worker_settings_exclude_source_secret(tmp_path):
    config,instance=fixture(tmp_path)
    expected={'type':'oauth','methodID':'chatgpt-token-sharing','access':'fake-access','refresh':'fake-refresh',
              'metadata':{'clientID':'client'}}
    with patch.object(worker,'native',return_value={'output':expected}) as call:
        assert native_credentials.resolve(config,instance,'client')==expected
        assert call.call_args.args[1]=='SOURCE_SECRET'
        assert call.call_args.args[3]['input']=={'id':'account','clientID':'client'}
    with patch.object(worker,'native') as call:
        with pytest.raises(native_credentials.CredentialUnavailable):native_credentials.resolve(config,instance,'other-client')
        call.assert_not_called()
    config['backends']['sol']['model']='fixture'
    settings=worker.settings(instance,'http://127.0.0.1:4212','WORKER_SECRET',config)
    assert 'SOURCE_SECRET' not in json.dumps(settings)
    assert settings['plugins'][-1]['options']['url'].endswith('/instances/job/credential')


def test_source_cannot_return_another_account_or_unconfigured_provider(tmp_path):
    config,instance=fixture(tmp_path)
    with patch.object(worker,'native',return_value={'output':{'type':'oauth','metadata':{'clientID':'other'}}}):
        with pytest.raises(native_credentials.CredentialUnavailable):native_credentials.resolve(config,instance,'client')
    config['backends']['sol']['provider']='github-copilot'
    with patch.object(worker,'native') as call:
        with pytest.raises(native_credentials.CredentialUnavailable):native_credentials.resolve(config,instance,'client')
        call.assert_not_called()


def test_endpoint_authentication_terminal_holds_and_secret_free_errors(tmp_path):
    import asyncio
    from aiohttp import ClientSession, web
    from cointos_scheduler import service, store
    from tests.scheduler.test_runtime import start
    config,instance=fixture(tmp_path)
    instance['state']='idle'
    root=store.initialize(tmp_path/'scheduler')
    with store.transaction(root) as db:store.put(db,'instances','job',instance)
    svc={'root':root,'token':'controller-only','config':config}
    async def run():
        app=web.Application();app['service']=svc;app.router.add_route('*','/{tail:.*}',service.handle)
        runner,url=await start(app)
        try:
            async with ClientSession() as http:
                path=url+'/instances/job/credential'
                headers={'Authorization':'Bearer '+service.instance_token(svc,'job')}
                with patch.object(native_credentials,'resolve',return_value={'access':'fake-current'}):
                    async with http.post(path,json={'clientID':'client'},headers=headers) as response:
                        assert response.status==200
                        assert response.headers['Cache-Control']=='no-store'
                    async with http.post(path,json={},headers={'Authorization':'Bearer wrong'}) as response:
                        assert response.status==401
                with patch.object(native_credentials,'resolve',side_effect=RuntimeError('SOURCE_SECRET')):
                    async with http.post(path,json={},headers=headers) as response:
                        assert response.status==503 and 'SOURCE_SECRET' not in await response.text()
                with store.transaction(root) as db:
                    instance['state']='stopped';store.put(db,'instances','job',instance)
                async with http.post(path,json={},headers=headers) as response:assert response.status==403
        finally:await runner.cleanup()
    asyncio.run(run())
