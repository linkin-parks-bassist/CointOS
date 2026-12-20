"""Managed OpenAI workers receive access only, including across concurrent renewal."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

import pytest

from cointos_scheduler import discovery, openai_lease
from tests.scheduler.test_native_credential_retry import setup


def credential(access='old-access', expires=1):
    return {'type': 'oauth', 'methodID': openai_lease.METHOD, 'access': access,
            'refresh': 'single-use-grant', 'expires': int(expires), 'metadata': {'clientID': 'fixture'}}


def set_value(path, value):
    with sqlite3.connect(path) as db:
        db.execute("UPDATE credential SET value=? WHERE integration_id='openai'", (json.dumps(value),))


def test_worker_receives_only_access_and_cannot_publish_it_back(tmp_path):
    _, canonical, worker_db, config = setup(tmp_path)
    backend = config['backends']['openai/fixture']
    value = credential('current-access', time.time() * 1000 + 3_600_000)
    set_value(canonical, value)
    baseline = discovery.credential_baseline(canonical, 'openai')
    openai_lease.seed(worker_db, openai_lease.account(backend))
    seeded = json.loads(discovery._credential_rows(worker_db, 'openai')[0]['value'])
    assert seeded['refresh'] == openai_lease.PLACEHOLDER
    assert seeded['access'] == value['access'] and seeded['expires'] == value['expires']
    issued = openai_lease.access(backend, baseline['id'], config, '')
    assert issued['access'] == value['access']
    assert issued['expires'] == value['expires']
    assert issued['refresh'] == openai_lease.PLACEHOLDER
    set_value(worker_db, issued)
    assert discovery.reconcile_credential(canonical, worker_db, 'openai', baseline)['reason'] == 'access-only'
    assert json.loads(openai_lease.account(backend)['value']) == value


def test_stale_refusal_uses_rotated_canonical_and_rejects_account_switch(tmp_path):
    _, canonical, worker_db, config = setup(tmp_path)
    backend = config['backends']['openai/fixture']
    current = credential('new-access', time.time() * 1000 + 3_600_000)
    set_value(canonical, current)
    set_value(worker_db, {**credential(), 'refresh': openai_lease.PLACEHOLDER})
    assert openai_lease.renew_rejected(backend, 'c1', 'old-access', config, '')
    assert json.loads(openai_lease.account(backend)['value']) == current
    with pytest.raises(ValueError, match='changed'):
        openai_lease.access(backend, 'another-account', config, '')


@pytest.mark.slow
def test_stock_opencode_concurrent_expiry_redeems_one_grant(tmp_path, monkeypatch):
    native = Path.home() / '.opencode/bin/opencode'
    if not native.is_file():
        pytest.skip('stock OpenCode unavailable')
    xdg = {key: str(tmp_path / key) for key in discovery.default_xdg()}
    env = {**os.environ, **xdg, 'OPENCODE_CONFIG_PROJECT_DISABLE': '1'}
    subprocess.run([native, '--standalone', 'models'], cwd=tmp_path, env=env, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    source = Path(xdg['XDG_DATA_HOME']) / 'opencode/opencode.db'
    ident = 'cre_fixture'
    with sqlite3.connect(source) as db:
        db.execute('INSERT INTO credential (id,integration_id,label,value,active,time_created,time_updated) '
                   'VALUES (?,?,?,?,1,1,1)', (ident, 'openai', 'fixture', json.dumps(credential())))
    # Substitute only the provider exchange. Stock OpenCode still takes its
    # native lock, resolves the active credential and commits the new generation.
    package = tmp_path / 'fixture-exchange'
    package.mkdir()
    (package / 'package.json').write_text('{"type":"module"}')
    fixture = package / 'index.mjs'
    receipt = tmp_path / 'redeemed'
    fixture.write_text("""
import {writeFileSync} from 'node:fs';
export default {id:'fixture-exchange',async setup(ctx) {
  await ctx.integration.transform(editor => {
    const method={id:'chatgpt-token-sharing',type:'oauth',label:'Generated token sharing'};
    editor.method.update({integrationID:'openai',method,authorize:async()=>{throw Error('fixture')},
      refresh:async value=>{
        writeFileSync(process.env.EXCHANGE_RECEIPT,'redeemed',{flag:'wx'});
        await new Promise(resolve=>setTimeout(resolve,200));
        return {...value,access:'new-access',refresh:'new-grant',expires:Date.now()+3600000};
      }});
  });
}};
""")
    wrapper = tmp_path / 'fixture-opencode'
    wrapper.write_text("""#!/usr/bin/env python3
import json, os, sys
cfg=json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
cfg['plugins'][:0]=['-opencode.provider.chatgpt', %r]
os.environ['OPENCODE_CONFIG_CONTENT']=json.dumps(cfg)
os.environ['EXCHANGE_RECEIPT']=%r
os.execv(%r,[%r,*sys.argv[1:]])
""" % (str(package), str(receipt), str(native), str(native)))
    wrapper.chmod(0o700)
    backend = {'mode': 'opencode', 'provider': 'openai', 'source_db': str(source)}
    config = {'opencode_discovery': {k.lower(): v for k, v in xdg.items()}}
    resolve = openai_lease.resolve
    def diagnose(executable, directory, env):
        try:
            return resolve(executable, directory, env)
        except Exception as error:
            logs = '\n'.join(p.read_text(errors='replace') for p in Path(xdg['XDG_DATA_HOME']).rglob('*.log'))
            pytest.fail(str(error) + '\n'.join(line for line in logs.splitlines() if 'WARN' in line or 'ERROR' in line))
    monkeypatch.setattr(openai_lease, 'resolve', diagnose)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(openai_lease.access, backend, ident, config, str(wrapper)) for _ in range(2)]
        issued = [future.result() for future in futures]
    assert receipt.read_text() == 'redeemed'
    assert all(v['access'] == 'new-access' and v['refresh'] == openai_lease.PLACEHOLDER for v in issued)
    assert json.loads(openai_lease.account(backend)['value'])['refresh'] == 'new-grant'
    with sqlite3.connect(source) as db:
        assert db.execute('SELECT count(*) FROM session_v2').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM session_message').fetchone()[0] == 0


def test_native_refusal_renews_same_input_before_publishing_a_failure(tmp_path):
    from cointos_scheduler import native_events, store, worker

    root, canonical, worker_db, config = setup(tmp_path)
    set_value(canonical, credential('new-access', time.time() * 1000 + 3_600_000))
    set_value(worker_db, {**credential(), 'refresh': openai_lease.PLACEHOLDER})
    with store.transaction(root) as db:
        instance = store.require(db, 'instances', 'child')
        instance['credential_lease'] = instance.pop('credential_sync')
        instance.update(state='idle', active_request='input')
        instance.pop('inference_blocked', None)
        store.put(db, 'instances', 'child', instance)
        pending = store.require(db, 'requests', 'input')
        pending.pop('inference_failure')
        pending['state'] = 'running'
        store.put(db, 'requests', 'input', pending)
        native_events.failure(db, instance, {'type': 'provider.auth'}, request='input')
        assert store.events(db, 'child', kind='credential.renewal_needed')
        assert not store.events(db, 'child', kind='native.error')
        assert not store.events(db, 'child', kind='inference.failed')
    assert worker.retry_native_credentials(root, 'child', 'input', config, 'old-access')
    with store.connect(root) as db:
        assert store.require(db, 'instances', 'child')['backend'] == 'openai/fixture'
        pending = store.require(db, 'requests', 'input')
        assert pending['recovery'] and pending['state'] == 'interrupted'
        assert 'inference_failure' not in pending


def test_canonical_commit_updates_idle_worker_without_a_request(tmp_path):
    import asyncio
    from cointos_scheduler import lifecycle_push

    async def verify():
        _, canonical, worker_db, config = setup(tmp_path)
        backend = config['backends']['openai/fixture']
        expiry = int(time.time() * 1000 + 3_600_000)
        set_value(canonical, credential(expires=expiry))
        with openai_lease.listener(tmp_path, backend, 'c1', config, '') as server, \
                subprocess.Popen(['sleep', '30']) as process:
            server.ready = True
            watcher = lifecycle_push.LifecycleWatcher(worker_db.parent, worker_db.name).start()
            dirty = watcher.subscribe()
            subscription = asyncio.create_task(openai_lease.propagate(backend, 'c1', worker_db, process, server))

            async def observe(expected, expected_expiry):
                async with asyncio.timeout(5):
                    while True:
                        dirty.clear()
                        value = discovery._credential_rows(worker_db, 'openai')[0]['value']
                        if expected in value:
                            saved = json.loads(value)
                            assert saved['refresh'] == openai_lease.PLACEHOLDER
                            assert saved['expires'] == expected_expiry
                            return
                        await dirty.wait()

            try:
                await observe('old-access', expiry)
                set_value(canonical, credential('rotated-access', expiry + 1000))
                await observe('rotated-access', expiry + 1000)
                assert server.last_issued is None  # Neither worker request nor socket lookup.
            finally:
                process.terminate()
                await asyncio.wait_for(subscription, timeout=5)
                watcher.close()
    asyncio.run(verify())


def test_seed_preserves_usable_access_without_exposing_refresh(tmp_path):
    _, canonical, worker_db, config = setup(tmp_path)
    value = credential('bootstrap-access', time.time() * 1000 + 3_600_000)
    set_value(canonical, value)
    backend = config['backends']['openai/fixture']
    openai_lease.seed(worker_db, openai_lease.account(backend))
    saved = json.loads(discovery._credential_rows(worker_db, 'openai')[0]['value'])
    assert saved['access'] == value['access'] and saved['expires'] == value['expires']
    assert saved['refresh'] == openai_lease.PLACEHOLDER
    rotated = credential('rotated-access', value['expires'] + 1000)
    set_value(canonical, rotated)
    openai_lease.seed(worker_db, openai_lease.account(backend))
    saved = json.loads(discovery._credential_rows(worker_db, 'openai')[0]['value'])
    assert saved['access'] == rotated['access'] and saved['expires'] == rotated['expires']
    assert saved['refresh'] == openai_lease.PLACEHOLDER


@pytest.mark.slow
def test_real_native_startup_resolves_before_and_after_access_hook(tmp_path, monkeypatch):
    """Provider startup may resolve credentials before configured plugins load."""
    from cointos_scheduler import store, worker, processes

    native = Path.home() / '.opencode/bin/opencode'
    if not native.is_file():
        pytest.skip('stock OpenCode unavailable')
    root, canonical, worker_db, config = setup(tmp_path)
    worker_db.unlink()  # Exercise first launch and stock schema initialization.
    set_value(canonical, credential('bootstrap-access', time.time() * 1000 + 3_600_000))
    config['opencode_binary'] = str(native)
    config['backends']['openai/fixture'].update(model='gpt-6.1-sol', provider_config={
        'settings': {'baseURL': 'http://127.0.0.1:1', 'retry': 0}})
    with store.connect(root) as db:
        instance = store.require(db, 'instances', 'child')
    instance.pop('session')
    directory = worker_db.parents[2]
    worker.prepare_native_context(directory, {'context': {'version': 1, 'instructions': ''}}, config['backends']['openai/fixture'])
    receipt = tmp_path / 'hook-result'
    before, after = tmp_path / 'before', tmp_path / 'after'
    for package in (before, after):
        package.mkdir()
        (package / 'package.json').write_text('{"type":"module"}')
    before_receipt = tmp_path / 'bootstrap-result'
    (before / 'index.mjs').write_text("""
import {writeFileSync} from 'node:fs';
export default {id:'fixture-before-access-hook',async setup(ctx) {
  await ctx.integration.transform(editor=>{
    const method=editor.method.list('openai').find(m=>m.id==='chatgpt-token-sharing');
    editor.method.update({integrationID:'openai',method,
      authorize:async()=>{throw Error('fixture')},
      refresh:async()=>{throw Error('Placeholder reached native refresh before access hook')}});
  });
  const connection=await ctx.integration.connection.active('openai');
  const value=await ctx.integration.connection.resolve(connection);
  if(value.access!=='bootstrap-access' || value.expires<=Date.now()) throw Error('Unusable startup access');
  writeFileSync(%s,'ok');
}};
""" % json.dumps(str(before_receipt)))
    (after / 'index.mjs').write_text("""
import {writeFileSync} from 'node:fs';
export default {id:'fixture-after-access-hook',async setup(ctx) {
  await ctx.session.hook('context', async()=>{
  const connection=await ctx.integration.connection.active('openai');
  const value=await ctx.integration.connection.resolve(connection);
  if(value.access!=='bootstrap-access' || value.expires<=Date.now() || value.refresh!=='cointos-managed-access-only')
    throw Error('Access hook did not receive usable parent-managed access');
  writeFileSync(%s,'ok');
  throw Error('Generated fixture finished before inference');
  });
}};
""" % json.dumps(str(receipt)))
    settings = worker.settings
    def ordered(*args, **kwargs):
        result = settings(*args, **kwargs)
        result['plugins'] = [str(before), *result['plugins'], str(after)]
        return result
    monkeypatch.setattr(worker, 'settings', ordered)
    process, url, _ = worker.launch(directory, instance, config, 'http://fixture', 'fixture')
    try:
        session = worker.native(url, 'fixture', 'session', {'title': 'Generated access-hook fixture'}, timeout=20)['data']['id']
        worker.native(url, 'fixture', f'session/{session}/prompt', {'text': 'Generated fixture.', 'resume': True}, timeout=20)
        worker.native(url, 'fixture', f'experimental/session/{session}/wait', {}, timeout=25)
        if not receipt.exists():
            pytest.fail(json.dumps(([p for p in worker.native(url, 'fixture', 'plugin')['data']
                                    if not p['id'].startswith('opencode.')], worker.history(url, 'fixture', session))))
        assert receipt.read_text() == 'ok'
        assert before_receipt.read_text() == 'ok'
        assert process.lease_server.ready
        assert process.lease_server.last_issued == 'bootstrap-access'
        assert json.loads(openai_lease.account(config['backends']['openai/fixture'])['value'])['refresh'] == 'single-use-grant'
    finally:
        processes.stop(process.pid, process=process)


@pytest.mark.slow
def test_real_native_location_switch_keeps_usable_worker_access(tmp_path):
    """A mid-session location switch must not send the placeholder through stock refresh."""
    import base64
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import urllib.request
    from cointos_scheduler import store, worker, processes

    native = Path.home() / '.opencode/bin/opencode'
    if not native.is_file():
        pytest.skip('stock OpenCode unavailable')
    root, canonical, worker_db, config = setup(tmp_path)
    worker_db.unlink()  # Exercise first launch and stock schema initialization.
    expiry = int(time.time() * 1000 + 3_600_000)
    set_value(canonical, credential('location-access', expiry))
    directory = worker_db.parents[2]
    target = tmp_path / 'target'
    target.mkdir()
    requests = []

    class Provider(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(body)
            if len(requests) > 1:
                items = [{'id': 'msg_fixture', 'type': 'message', 'status': 'completed',
                          'role': 'assistant', 'content': [
                              {'type': 'output_text', 'text': 'Fixture complete.', 'annotations': []}]}]
            else:
                code = ('return await tools.opencode.session.move({directory: %s})'
                        % json.dumps(str(target)))
                items = [{'id': 'fc_fixture', 'type': 'function_call', 'status': 'completed',
                          'call_id': 'call_fixture', 'name': 'execute',
                          'arguments': json.dumps({'code': code})}]
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            events = []

            def event(payload):
                events.append(b'data: ' + json.dumps(payload).encode() + b'\n\n')

            base = {'id': 'resp_fixture', 'object': 'response', 'created_at': int(time.time()),
                    'status': 'in_progress', 'model': 'gpt-6.1-sol', 'output': [],
                    'parallel_tool_calls': True, 'tool_choice': 'auto', 'tools': [], 'usage': None}
            event({'type': 'response.created', 'response': base})
            for index, item in enumerate(items):
                if item['type'] == 'message':
                    event({'type': 'response.output_item.added', 'output_index': index,
                           'item': {**item, 'content': [], 'status': 'in_progress'}})
                    part = {'type': 'output_text', 'text': '', 'annotations': []}
                    text = item['content'][0]['text']
                    event({'type': 'response.content_part.added', 'item_id': item['id'],
                           'output_index': index, 'content_index': 0, 'part': part})
                    event({'type': 'response.output_text.delta', 'item_id': item['id'],
                           'output_index': index, 'content_index': 0, 'delta': text})
                    event({'type': 'response.output_text.done', 'item_id': item['id'],
                           'output_index': index, 'content_index': 0, 'text': text})
                    event({'type': 'response.content_part.done', 'item_id': item['id'],
                           'output_index': index, 'content_index': 0,
                           'part': {**part, 'text': text}})
                    event({'type': 'response.output_item.done', 'output_index': index, 'item': item})
                else:
                    event({'type': 'response.output_item.added', 'output_index': index,
                           'item': {**item, 'arguments': '', 'status': 'in_progress'}})
                    arguments = item['arguments']
                    event({'type': 'response.function_call_arguments.delta', 'item_id': item['id'],
                           'output_index': index, 'delta': arguments})
                    event({'type': 'response.function_call_arguments.done', 'item_id': item['id'],
                           'output_index': index, 'arguments': arguments})
                    event({'type': 'response.output_item.done', 'output_index': index, 'item': item})
            completed = {**base, 'status': 'completed', 'output': items,
                         'usage': {'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2,
                                   'input_tokens_details': {'cached_tokens': 0},
                                   'output_tokens_details': {'reasoning_tokens': 0}}}
            event({'type': 'response.completed', 'response': completed})
            events.append(b'data: [DONE]\n\n')
            raw = b''.join(events)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    threading.Thread(target=provider.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
    backend = config['backends']['openai/fixture']
    backend.update(model='gpt-6.1-sol', provider_config={
        'settings': {'baseURL': f'http://127.0.0.1:{provider.server_port}', 'retry': 0}})
    config['opencode_binary'] = str(native)
    with store.connect(root) as db:
        instance = store.require(db, 'instances', 'child')
    instance.pop('session', None)
    instance['station']['tools'] = ['*']
    worker.prepare_native_context(directory, {'context': {
        'version': 1, 'instructions': 'Location switch fixture.'}}, backend)
    process, url, _ = worker.launch(directory, instance, config, 'http://127.0.0.1:1', 'fixture')
    password = (directory / 'password').read_text()
    try:
        session = worker.native(url, password, 'session', {
            'title': 'Location switch fixture',
            'location': {'directory': instance['station']['directory']},
            'agent': 'build'})['data']['id']
        worker.native(url, password, f'session/{session}/prompt', {
            'text': 'Move location, then finish.', 'resume': True})
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            messages = worker.native(url, password, f'experimental/session/{session}/export',
                                     timeout=5)['data']['messages']
            switched = any(m.get('type') == 'location-switched' and
                           m.get('location', {}).get('directory') == str(target) for m in messages)
            complete = any(m.get('type') == 'assistant' and m.get('finish') == 'stop' and
                           any(part.get('type') == 'text' and part.get('text') == 'Fixture complete.'
                               for part in m.get('content', [])) for m in messages)
            if switched and complete and any(m.get('type') == 'idle' for m in messages):
                break
            time.sleep(.1)
        else:
            pytest.fail('location switch did not complete: ' + json.dumps(messages))
        assert not [m for m in messages if m.get('error')], messages
        assert len(requests) >= 2
        saved = json.loads(discovery._credential_rows(worker_db, 'openai')[0]['value'])
        assert saved['refresh'] == openai_lease.PLACEHOLDER
        assert saved['access'] == 'location-access' and saved['expires'] == expiry
        assert process.lease_server.ready
        assert process.lease_server.last_issued == 'location-access'
        logs = '\n'.join(p.read_text(errors='replace')
                         for p in (directory / 'data/opencode/log').glob('*.log'))
        assert 'Failed to drain Session' not in logs
    finally:
        processes.stop(process.pid, process=process)
        provider.shutdown()
        provider.server_close()
