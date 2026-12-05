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
            'refresh': 'single-use-grant', 'expires': expires, 'metadata': {'clientID': 'fixture'}}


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
    assert seeded['access'] == value['access'] and seeded['expires'] == 1
    issued = openai_lease.access(backend, baseline['id'], config, '')
    assert issued['access'] == value['access']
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
def test_stock_opencode_concurrent_expiry_redeems_one_grant(tmp_path):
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
    const method=editor.method.list('openai').find(m=>m.id==='chatgpt-token-sharing');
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
cfg['plugins'].insert(0, %r)
os.environ['OPENCODE_CONFIG_CONTENT']=json.dumps(cfg)
os.environ['EXCHANGE_RECEIPT']=%r
os.execv(%r,[%r,*sys.argv[1:]])
""" % (str(package), str(receipt), str(native), str(native)))
    wrapper.chmod(0o700)
    backend = {'mode': 'opencode', 'provider': 'openai', 'source_db': str(source)}
    config = {'opencode_discovery': {k.lower(): v for k, v in xdg.items()}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(openai_lease.access, backend, ident, config, str(wrapper)) for _ in range(2)]
        issued = [future.result() for future in futures]
    assert receipt.read_text() == 'redeemed'
    assert all(v['access'] == 'new-access' and v['refresh'] == openai_lease.PLACEHOLDER for v in issued)
    assert json.loads(openai_lease.account(backend)['value'])['refresh'] == 'new-grant'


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
        set_value(canonical, credential())
        with openai_lease.listener(tmp_path, backend, 'c1', config, '') as server, \
                subprocess.Popen(['sleep', '30']) as process:
            watcher = lifecycle_push.LifecycleWatcher(worker_db.parent, worker_db.name).start()
            dirty = watcher.subscribe()
            subscription = asyncio.create_task(openai_lease.propagate(backend, 'c1', worker_db, process, server))

            async def observe(expected):
                async with asyncio.timeout(5):
                    while True:
                        dirty.clear()
                        value = discovery._credential_rows(worker_db, 'openai')[0]['value']
                        if expected in value:
                            assert json.loads(value)['refresh'] == openai_lease.PLACEHOLDER
                            return
                        await dirty.wait()

            try:
                await observe('old-access')
                set_value(canonical, credential('rotated-access'))
                await observe('rotated-access')
                assert server.last_issued is None  # Neither worker request nor socket lookup.
            finally:
                process.terminate()
                await asyncio.wait_for(subscription, timeout=5)
                watcher.close()
    asyncio.run(verify())
