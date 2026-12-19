import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from cointos_scheduler import backend_profiles, cache_snapshots, injection, service, store


def config():
    profiles = json.loads((Path(__file__).parents[2] / 'examples/cointel.profiles.json').read_text())
    route = dict(profiles['qwen4-native']['match'], mode='step', location='local', prefix_selection=True)
    return dict(backends={'local': route, 'alias': route.copy()}, backend_profiles=profiles)


def test_matching_and_overrides_are_scoped(tmp_path):
    cfg = config()
    path = tmp_path / 'server.json'
    path.with_suffix('.profiles.json').write_text(json.dumps(cfg.pop('backend_profiles')))
    path.write_text(json.dumps(cfg))
    cfg = backend_profiles.load(path)
    original = backend_profiles.settings_key(cfg)
    assert backend_profiles.preview(path)['slice_seconds'] == 5
    backend_profiles.resolve(cfg)
    assert all(b['resident_injection'] for b in cfg['backends'].values())
    assert all('prefill_progress_tokens' not in b for b in cfg['backends'].values())
    switched = config()
    for route in switched['backends'].values():
        route.update(switched['backend_profiles']['qfn-halogen']['match'])
    assert backend_profiles.settings_key(switched) != original
    assert backend_profiles.resolve(switched)['local']['profile'] == 'qfn-halogen'
    assert 'resident_injection' not in switched['backends']['local']
    other = config()
    other['backends']['alias']['namespace'] = 'other'
    assert backend_profiles.resolve(other)['alias']['profile'] is None
    assert 'resident_guards' not in other['backends']['alias']


def test_invalid_or_duplicate_profiles():
    cfg = config()
    cfg['backend_profiles']['duplicate'] = cfg['backend_profiles']['qwen4-native']
    with pytest.raises(ValueError, match='duplicates'):
        backend_profiles.resolve(cfg)
    del cfg['backend_profiles']['duplicate']
    cfg['backend_profiles']['qwen4-native']['settings']['prefill_progress_tokens'] = 0
    with pytest.raises(ValueError, match='prefill_progress_tokens'):
        backend_profiles.resolve(cfg)


@pytest.mark.parametrize('resident, prefix, expected', [(True, True, 0), (True, False, 1), (False, True, 1)])
def test_injection_preserves_fallback(tmp_path, resident, prefix, expected):
    async def run():
        root = store.initialize(tmp_path)
        with store.transaction(root) as db:
            store.put(db, 'instances', 'probe', dict(id='probe', state='idle', priority=1))
        future = asyncio.get_running_loop().create_future()
        backend = dict(mode='step', location='local', resident_injection=resident, prefix_selection=prefix)
        job = dict(id='j', owner='probe', backend=backend, future=future, priority=1,
                   yield_check=lambda: ['event'], native=None)
        svc = dict(root=root, pools={'p': {'j': job}}, closing=False,
                   config=dict(slice_seconds=1, backends={}), admission_pools={'p': None})
        with patch.object(cache_snapshots, 'capture_interrupted') as save, \
             patch.object(service, '_is_local_job', return_value=False):
            task = asyncio.create_task(service.dispatch_pool(svc, 'p'))
            try:
                with pytest.raises(injection.ContextInjected):
                    await asyncio.wait_for(future, 1)
                assert save.await_count == expected
            finally:
                svc['closing'] = True
                service._notify_pool(svc, 'p')
                await task
    asyncio.run(run())


def test_idle_interval_is_scoped_and_preserves_disk_cache():
    cfg = config()
    for route in cfg['backends'].values():
        route['snapshots'] = True
    cfg['backends']['alias']['namespace'] = 'other'
    routes = backend_profiles.resolve(cfg)
    key = 'idle_snapshot_interval_seconds'
    assert routes['local']['settings'][key] == 3600
    assert key not in routes['alias']['settings']
    assert cfg['backends']['local']['snapshots'] is True
    for invalid in (-1, 0, True, '3600', float('inf')):
        cfg['backend_profiles']['qwen4-native']['settings'][key] = invalid
        with pytest.raises(ValueError, match=key):
            backend_profiles.resolve(cfg)
