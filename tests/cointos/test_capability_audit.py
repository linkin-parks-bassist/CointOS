"""Second-pass autonomous capability audit fixes (generated fixtures only)."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cointos import (
    event_resources,
    mcp,
    parentage,
    service,
    sources,
    storage as dbs,
    tool_views,
)


def _make_service(root, config=None):
    return {
        'root': Path(root),
        'config': config or {},
        'token': 'test-token',
        'runtime_token': 'test-runtime-token',
    }


def _active_snapshot(execution, station=None):
    return {
        'phase': 'running',
        'revision': 1,
        'instance': {
            'id': execution,
            'station': station or {'id': 'st', 'tools': ['*']},
        },
        'requests': [],
    }


class SecondPassAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        dbs.initialize(self.state)
        self.home = self.root / 'home'
        self.projects = self.home / 'Projects'
        self.personal = self.home / 'Personal'
        self.projects.mkdir(parents=True)
        self.personal.mkdir(parents=True)
        (self.projects / 'work.log').write_text('generated work log')
        (self.personal / 'secret.log').write_text('generated protected fixture')

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_identity(self, ident='worker', *, station_id='st', station=None,
                       backend='local', backend_location='local', local_only=False,
                       definition=None, publish=None):
        st = station or {
            'id': station_id,
            'directory': str(self.home),
            'local_only': local_only,
            'tools': ['*'],
        }
        exec_id = f'exec_{ident}'
        with dbs.transaction(self.state) as db:
            dbs.put(db, 'stations', st['id'], st)
            dbs.put(db, 'identities', ident, {
                'id': ident,
                'state': 'active',
                'station': st['id'],
                'backend': backend,
                'backend_location': backend_location,
                'local_only': local_only,
                'instance': exec_id,
                'publish': publish if publish is not None else ['*'],
                'definition': definition or {},
            })
            dbs.put(db, 'actors', exec_id, {
                'execution': exec_id,
                'identity': ident,
                'ephemeral': False,
            })
            dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages', 'recipient_field': 'payload.to'})
        return {'execution': exec_id, 'identity': ident, 'ephemeral': False}, st

    def test_s01_ancestor_filesystem_watch_prunes_protected_root(self):
        svc = _make_service(self.state)
        actor, _ = self._seed_identity('worker')
        with dbs.transaction(self.state) as db:
            ident = dbs.require(db, 'identities', 'worker')
        binding = {'directory': str(self.home), 'forbidden_roots': [str(self.personal)]}
        event_resources.manage(svc, actor, ident, binding, 'create_stream', {'id': 'worker.logs'})

        # Watching ancestor dir (/home) while /home/Personal is protected is now allowed.
        receipt = event_resources.manage(svc, actor, ident, binding, 'configure_source', {
            'id': 'src.home',
            'kind': 'filesystem',
            'stream': 'worker.logs',
            'path': str(self.home),
            'glob': '**/*.log',
            'initial': 'all',
        })
        self.assertEqual(receipt['kind'], 'filesystem')

        # Polling observes Projects/work.log and never exposes Personal/secret.log.
        with dbs.transaction(self.state) as db:
            source_cfg = dbs.require(db, 'sources', receipt['id'])
        (self.home/'private-link').symlink_to(self.personal,target_is_directory=True)
        (self.home/'private-file.log').symlink_to(self.personal/'secret.log')
        scandir=sources.os.scandir
        def checked_scandir(path):
            self.assertFalse(Path(path).resolve().is_relative_to(self.personal))
            return scandir(path)
        with patch.object(sources.os,'scandir',side_effect=checked_scandir):
            obs, cursor = sources.files(source_cfg, None, time.time())
        observed_paths = {item['payload']['path'] for item in obs}
        self.assertNotIn(str(self.home/'private-file.log'),observed_paths)
        self.assertIn(str((self.projects / 'work.log').resolve()), observed_paths)
        self.assertNotIn(str((self.personal / 'secret.log').resolve()), observed_paths)
        self.assertNotIn(str((self.personal / 'secret.log').resolve()), cursor['files'])

        # Directly watching inside Personal is still rejected.
        with self.assertRaisesRegex(ValueError, 'protected root'):
            event_resources.manage(svc, actor, ident, binding, 'configure_source', {
                'id': 'src.denied',
                'kind': 'filesystem',
                'stream': 'worker.logs',
                'path': str(self.personal),
            })

    def test_s02_relative_filesystem_source_resolves_against_station_directory(self):
        svc = _make_service(self.state)
        actor, _ = self._seed_identity('worker')
        with dbs.transaction(self.state) as db:
            ident = dbs.require(db, 'identities', 'worker')
        binding = {'directory': str(self.home), 'forbidden_roots': [str(self.personal)]}
        event_resources.manage(svc, actor, ident, binding, 'create_stream', {'id': 'worker.rel'})

        receipt = event_resources.manage(svc, actor, ident, binding, 'configure_source', {
            'id': 'src.rel',
            'kind': 'filesystem',
            'stream': 'worker.rel',
            'path': 'Projects',
            'glob': '*.log',
            'initial': 'all',
        })
        with dbs.transaction(self.state) as db:
            saved = dbs.require(db, 'sources', receipt['id'])
        self.assertEqual(saved['path'], str(self.projects.resolve()))

    async def test_s03_missing_tool_provider_does_not_brick_agent_tools(self):
        svc = _make_service(self.state, config={'tool_providers': {}})
        actor, st = self._seed_identity(
            'worker',
            definition={'tool_providers': ['removed_provider']},
        )
        catalog = await service.tool(svc, actor, 'catalog', {})
        tool_names = {item['name'] for item in catalog}
        self.assertIn('send_message', tool_names)

        with patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value=_active_snapshot(actor['execution'], st))):
            streams = await service.tool(svc, actor, 'list_streams', {})
        self.assertIsInstance(streams, list)

    async def test_broken_provider_import_bind_or_catalog_does_not_block_core_tools(self):
        import types
        for stage in ('import','bind','catalog'):
            with self.subTest(stage=stage):
                svc=_make_service(self.state,{'tool_providers':{'broken':{'module':'generated.broken'}}})
                actor,station=self._seed_identity('worker',definition={'tool_providers':['broken']})
                def bind(provider,binding):
                    if stage=='bind':raise RuntimeError('generated bind failure')
                    return provider
                def catalog(provider):
                    if stage=='catalog':raise RuntimeError('generated catalog failure')
                    return []
                adapter=types.SimpleNamespace(bind=bind,catalog=catalog)
                with patch.object(service.importlib,'import_module',side_effect=ImportError('generated') if stage=='import' else None,return_value=adapter):
                    tools=await service.tool(svc,actor,'catalog',{})
                    self.assertIn('send_message',{tool['name'] for tool in tools})
                    with patch.object(service.execution_state,'snapshot',new=AsyncMock(return_value=_active_snapshot(actor['execution'],station))):
                        self.assertIsInstance(await service.tool(svc,actor,'list_streams',{}),list)

        with patch.object(service.importlib,'import_module',return_value=types.SimpleNamespace(catalog=lambda config:[])):
            await service.tool(svc,actor,'catalog',{})
        with dbs.connect(self.state) as db:
            self.assertIsNone(dbs.get(db,'service_status','tool_provider:worker:broken'))

    def test_s04_parent_can_subscribe_to_owned_child_lifecycle_stream(self):
        svc = _make_service(self.state)
        actor, _ = self._seed_identity('parent', definition={'subscribe': ['agent.messages']})
        other_actor, _ = self._seed_identity('other', definition={'subscribe': ['agent.messages']})
        with dbs.transaction(self.state) as db:
            dbs.put(db, 'ephemera', 'job_child', {
                'id': 'job_child', 'origin': 'job_child', 'parent': 'parent',
                'station': 'st', 'backend': 'local', 'state': 'running',
            })
            dbs.put(db, 'streams', 'agent.lifecycle.job_child', {'id': 'agent.lifecycle.job_child'})

        # Parent with restricted subscribe ceiling can subscribe to its own child's lifecycle stream.
        subs = service.event_subscriptions(svc, actor, {'streams': ['agent.lifecycle.job_child']})
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]['stream'], 'agent.lifecycle.job_child')

        # Unrelated identity is still rejected.
        with self.assertRaisesRegex(ValueError, 'another identity'):
            service.event_subscriptions(svc, other_actor, {'streams': ['agent.lifecycle.job_child']})

    async def test_s05_semantic_subscription_on_local_only_stream_enforces_locality(self):
        svc = _make_service(self.state)
        actor, st = self._seed_identity('worker', backend='local', backend_location='local', local_only=False)
        with dbs.transaction(self.state) as db:
            dbs.put(db, 'streams', 'private.local', {'id': 'private.local', 'local_only': True})
            dbs.put(db, 'streams', 'public.out', {'id': 'public.out', 'local_only': False})
            dbs.put(db, 'streams', 'private.out', {'id': 'private.out', 'local_only': True})

        backends = {'local': {'location': 'local'}, 'cloud': {'location': 'hosted'}}
        with patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value=_active_snapshot(actor['execution'], st))), \
             patch.object(service, 'runtime', new=AsyncMock(return_value=backends)):
            # Hosted evaluator_backend on local_only stream must be rejected.
            with self.assertRaisesRegex(ValueError, 'local'):
                await service.tool(svc, actor, 'subscribe_events', {
                    'streams': ['private.local'],
                    'condition': 'detect alert',
                    'result_stream': 'private.out',
                    'evaluator_backend': 'cloud',
                })

            # Non-local_only result_stream on local_only watched stream must be rejected.
            with self.assertRaisesRegex(ValueError, 'restricted result_stream'):
                await service.tool(svc, actor, 'subscribe_events', {
                    'streams': ['private.local'],
                    'condition': 'detect alert',
                    'result_stream': 'public.out',
                    'evaluator_backend': 'local',
                })

            # Local evaluator_backend + local_only result_stream succeeds.
            res = await service.tool(svc, actor, 'subscribe_events', {
                'streams': ['private.local'],
                'condition': 'detect alert',
                'result_stream': 'private.out',
                'evaluator_backend': 'local',
            })
            self.assertEqual(len(res['subscriptions']), 1)

    async def test_s06_revive_ephemeral_reselects_local_backend_when_not_explicit(self):
        svc = _make_service(self.state)
        _, st = self._seed_identity('worker', backend='local_new', backend_location='local')
        origin = 'job_orig'
        folder = self.state / 'ephemera' / origin
        (folder / '.knowledge').mkdir(parents=True)
        (folder / 'agent.json').write_text('{}')
        with dbs.transaction(self.state) as db:
            dbs.put(db, 'ephemera', origin, {
                'id': origin,
                'origin': origin,
                'parent': 'worker',
                'station': 'st',
                'backend': 'local_old',
                'backend_explicit': False,
                'compaction': True,
                'state': 'complete',
                'options': {
                    'station': st,
                    'policy': {},
                    'priority': 1,
                    'weight': 1,
                    'instructions': 'generated',
                    'parent_knowledge': 'read',
                    'notify_parent': True,
                },
            })

        async def fake_runtime(_svc, action, body=None):
            if action == 'backends':
                return {'local_new': {'location': 'local'}}
            if action == f'instances/{origin}/transcript':
                return {'format': 'opencode.projected.v1', 'data': {'info': {'id': origin}, 'messages': [{'role': 'user', 'text': 'hi'}]}}
            raise AssertionError(f'unexpected runtime call: {action}')

        captured = {}
        async def fake_spawn(_svc, ident, text, op, **kwargs):
            captured['backend'] = kwargs['backend']
            return {'id': 'job_revived', 'origin': origin, 'state': 'running'}

        with patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value={'phase': 'complete', 'instance': {'id': origin}})), \
             patch.object(service, 'runtime', side_effect=fake_runtime), \
             patch.object(service, 'spawn', side_effect=fake_spawn):
            revived = await service.revive_ephemeral(svc, 'worker', {'id': origin, 'operation': 'op1', 'text': 'continue'})
        self.assertEqual(revived['id'], 'job_revived')
        self.assertIsNone(captured['backend'])

    async def test_s07_schedule_event_marks_local_only_and_resets_cursor_on_change(self):
        svc = _make_service(self.state)
        actor, st = self._seed_identity('priv', local_only=True)
        with patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value=_active_snapshot(actor['execution'], st))):
            first = await service.tool(svc, actor, 'schedule_event', {
                'id': 'check', 'message': 'ping', 'every_seconds': 60,
            })
            with dbs.transaction(self.state) as db:
                stream_rec = dbs.require(db, 'streams', first['stream'])
                self.assertEqual(stream_rec.get('owner'), 'priv')
                self.assertNotIn('local_only', stream_rec)
                self.assertEqual(stream_rec.get('allowed_providers'), ['local'])
                dbs.put(db, 'cursors', first['id'], {'last_fired': time.time()})
                dbs.put(db, 'source_status', first['id'], {'ok': True})

            # Updating the schedule timing resets stale cursor and source_status.
            await service.tool(svc, actor, 'schedule_event', {
                'id': 'check', 'message': 'ping', 'every_seconds': 120,
            })
            with dbs.transaction(self.state) as db:
                self.assertIsNone(dbs.get(db, 'cursors', first['id']))
                self.assertIsNone(dbs.get(db, 'source_status', first['id']))

    def test_s08_mcp_tools_call_handles_null_arguments(self):
        env = {'COINTOS_URL': 'http://127.0.0.1:9', 'COINTOS_TOKEN': 'tok'}
        seen = []
        def fake_call(url, token, path, body, timeout=None):
            seen.append((path, body))
            return {'ok': True}

        with patch.dict(os.environ, env), patch.object(mcp, 'call', side_effect=fake_call):
            req = {'method': 'tools/call', 'params': {'name': 'wait_for_events', 'arguments': None}}
            res = mcp.respond(req)
            self.assertEqual(res, {'content': []})
            self.assertIsNone(req['params']['arguments'])
            self.assertEqual(seen[0][0], 'tools/wait_for_events')
            self.assertIn('id', seen[0][1])

            res_bad = mcp.respond({'method': 'tools/call', 'params': {'name': 'list_streams', 'arguments': 'not-a-dict'}})
            self.assertTrue(res_bad.get('isError'))

    def test_s09_tool_views_preserves_retained_result_and_state_on_null_runtime_fields(self):
        record = {'id': 'job1', 'origin': 'job1', 'state': 'complete', 'result': 'retained answer'}
        observed = {'phase': None, 'revision': 3, 'instance': {'id': 'job1', 'result': None}}
        view = tool_views.job(record, observed)
        self.assertEqual(view['state'], 'unknown')
        self.assertEqual(view['result'], 'retained answer')

        # Explicit empty string from runtime is still respected.
        view_empty = tool_views.job(record, {'phase': 'complete', 'instance': {'id': 'job1', 'result': ''}})
        self.assertEqual(view_empty['result'], '')

    async def test_s10_inbox_normalizes_null_after_and_defaults_invalid_after(self):
        import io
        from contextlib import redirect_stderr
        svc = _make_service(self.state)
        actor, st = self._seed_identity('alice')
        with dbs.transaction(self.state) as db:
            service.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'hello'}, 'system', 'op-msg-1')

        with patch.object(service.execution_state, 'snapshot', new=AsyncMock(return_value=_active_snapshot(actor['execution'], st))):
            msgs = await service.tool(svc, actor, 'inbox', {'after': None})
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]['payload']['text'], 'hello')

            # Optional cursor failures degrade to the default instead of failing the read.
            for bad in ('0', -1, True, 1.5):
                buf = io.StringIO()
                with redirect_stderr(buf):
                    msgs = await service.tool(svc, actor, 'inbox', {'after': bad})
                self.assertEqual(len(msgs), 1)
                self.assertEqual(msgs[0]['payload']['text'], 'hello')
                self.assertIn(f'ignoring unusable inbox after={bad!r}; using default 0', buf.getvalue())

    def test_s11_tool_catalog_revision_tracks_station_file_grants_and_isolates_provider_errors(self):
        svc = _make_service(self.state, config={
            'tool_providers': {
                'broken': {'module': 'cointos._nonexistent_provider_module'},
            }
        })
        self._seed_identity('worker', station={'id': 'st', 'directory': str(self.home), 'filesystem_roots': [str(self.projects)]})

        # Broken provider does not crash tool_catalog_revision.
        rev1 = service.tool_catalog_revision(svc)
        self.assertIn('version', rev1)

        # Updating station file grants bumps catalog revision and emits tools.changed.
        with dbs.transaction(self.state) as db:
            st = dbs.require(db, 'stations', 'st')
            st['read_paths'] = [str(self.home)]
            dbs.put(db, 'stations', 'st', st)
        rev2 = service.tool_catalog_revision(svc, force=True)  # bypass the 30 s catalog cache
        self.assertNotEqual(rev1['version'], rev2['version'])
        self.assertGreater(rev2['seq'], rev1['seq'])

    def test_s12_publish_tx_routes_revived_job_and_parentage_uses_canonical_grant(self):
        svc = _make_service(self.state)
        _, st = self._seed_identity('worker', backend='local', backend_location='local')
        with dbs.transaction(self.state) as db:
            # Original job was local, revived successor is hosted.
            dbs.put(db, 'ephemera', 'job_v1', {
                'id': 'job_v1', 'origin': 'job_v1', 'parent': 'worker',
                'station': 'st', 'backend': 'local', 'backend_location': 'local',
                'successor': 'job_v2',
                'options': {'station': dict(st), 'priority': 1, 'weight': 1},
            })
            dbs.put(db, 'ephemera', 'job_v2', {
                'id': 'job_v2', 'origin': 'job_v1', 'parent': 'worker',
                'station': 'st', 'backend': 'cloud', 'backend_location': 'hosted',
                'options': {'station': dict(st), 'priority': 1, 'weight': 1},
            })
            dbs.put(db, 'streams', 'local.msg', {'id': 'local.msg', 'local_only': True, 'recipient_field': 'payload.to'})

            # Publishing local-only event addressed to job_v1 checks current successor (job_v2, hosted) and blocks it.
            with self.assertRaisesRegex(ValueError, 'local'):
                service.publish_tx(db, 'local.msg', 'message.sent', {'to': 'job_v1', 'text': 'secret'}, 'system', 'op-local-1')

            # Live filesystem restrictions propagate; station provider copies cannot change the job grant.
            live_st = dbs.require(db, 'stations', 'st')
            live_st['local_only'] = True
            live_st['forbidden_roots'] = [str(self.personal)]
            dbs.put(db, 'stations', 'st', live_st)

            parent, stations, _ = parentage.resolve(db, 'worker', 'job_v1')
            self.assertNotIn('local_only', stations['st'])
            self.assertIsNone(stations['st'].get('allowed_providers'))
            self.assertIsNone(parent.get('allowed_providers'))
            self.assertIn(str(self.personal), stations['st'].get('forbidden_roots', []))


if __name__ == '__main__':
    unittest.main()
