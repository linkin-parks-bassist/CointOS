"""Generated station validation and failed-daemon binding recovery, without inference."""
import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cointos import service, storage as dbs


class BindingRuntime:
    def __init__(self, phase='idle'):
        self.phase=phase
        self.calls=[]
        self.revision=1
        self.instance={'id':'execution','session':'ses_preserved','backend':'local','state':phase}

    async def __call__(self, state, path, body=None):
        self.calls.append((path,body))
        if path=='backends':return {'local':{'location':'local'}}
        if path=='instances/execution/status':
            return {'phase':self.phase,'revision':self.revision,'requests':[], 'instance':dict(self.instance)}
        if path=='instances/execution':return dict(self.instance)
        if path=='instances/execution/control':
            self.revision+=1
            self.phase={'stop':'stopped','resume':'idle'}[body['action']]
            self.instance.update(state=self.phase)
            if body['action']=='resume':
                self.instance.update(server_url='http://generated',worker_protocol=2,server_pid=123,pid=122)
            return {'status':{'phase':self.phase,'revision':self.revision,'requests':[], 'instance':dict(self.instance)}}
        if path in ('instances/execution/binding','instances/execution/backend'):
            self.instance.update(backend=body['backend'],station=body.get('station',{}))
            return dict(self.instance)
        if path.startswith('instances/execution/events'):
            return [{'seq':self.revision,'owner':'execution','kind':'daemon.ready','data':{},'at':1}]
        raise AssertionError('unexpected generated runtime path: '+path)


class StationRebind(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='generated-station-rebind-')
        self.root=dbs.initialize(Path(self.temp.name)/'events')
        self.workspace=Path(self.temp.name)/'workspace';self.workspace.mkdir()
        self.private=self.root/'identities'/'agent'/'.knowledge';self.private.mkdir(parents=True)
        self.global_tree=Path(self.temp.name)/'global';self.global_tree.mkdir()
        self.state={'root':self.root,'url':'http://generated','token':'generated',
                    'config':{'global_tree':str(self.global_tree)}}
        self.identity={'id':'agent','instance':'execution','state':'active','station':'old',
                       'backend':'local','compaction':True,'private_tree':str(self.private),
                       'definition':{'id':'agent','station':'old','backend':'local'}}
        with dbs.transaction(self.root) as db:
            dbs.put(db,'identities','agent',self.identity)
            dbs.put(db,'actors','execution',{'identity':'agent','execution':'execution','ephemeral':False})
            dbs.put(db,'stations','old',{'id':'old','directory':str(self.workspace),'tools':[],'knowledge':False})

    def tearDown(self):self.temp.cleanup()

    def get(self,kind,key):
        with contextlib.closing(dbs.connect(self.root)) as db:return dbs.get(db,kind,key)

    async def test_missing_explicit_knowledge_project_rejected_before_stop_or_mutation(self):
        station={'id':'bad','directory':str(self.workspace),'tools':[],
                 'knowledge_project':str(self.workspace)}
        with dbs.transaction(self.root) as db:dbs.put(db,'stations','bad',station)
        runtime=BindingRuntime()
        with patch.object(service,'runtime',runtime):
            with self.assertRaises(ValueError):
                await service.change_backend(self.state,'agent',{'id':'bad-change','backend':'local','station':'bad'})
        self.assertEqual(self.get('identities','agent')['state'],'active')
        self.assertIsNone(self.get('backend_changes','bad-change'))
        self.assertFalse(any(path.endswith(('/control','/binding','/backend')) for path,_ in runtime.calls))

    async def test_failed_daemon_can_explicitly_replace_binding_without_replacing_session(self):
        station={'id':'fixed','directory':str(self.workspace),'tools':[],'knowledge':False}
        with dbs.transaction(self.root) as db:dbs.put(db,'stations','fixed',station)
        runtime=BindingRuntime('failed')
        body={'id':'recover-binding','backend':'local','station':'fixed'}
        with patch.object(service,'runtime',runtime):
            result=await service.change_backend(self.state,'agent',body)
            calls_before=len(runtime.calls)
            replay=await service.change_backend(self.state,'agent',body)
        self.assertEqual(result['station'],'fixed')
        self.assertEqual(result['state'],'active')
        self.assertEqual(replay['instance'],'execution')
        self.assertEqual(runtime.instance['session'],'ses_preserved')
        self.assertEqual(self.get('backend_changes','recover-binding')['state'],'applied')
        actions=[data['action'] for path,data in runtime.calls if path.endswith('/control')]
        self.assertEqual(actions,['stop','resume'])
        self.assertFalse(any(path.endswith('/control') for path,_ in runtime.calls[calls_before:]))

    async def test_station_repair_preserves_never_started_queued_input_through_real_controls(self):
        from cointos_scheduler import service as lower,store,execution_status
        station={'id':'fixed-queued','directory':str(self.workspace),'tools':[],'knowledge':False}
        with dbs.transaction(self.root) as db:dbs.put(db,'stations',station['id'],station)
        runtime_root=store.initialize(Path(self.temp.name)/'runtime')
        backend={'mode':'request','location':'local','url':'http://generated.invalid/v1','model':'generated'}
        lower_state={'root':runtime_root,'config':{'backends':{'local':backend},'poll_seconds':.01},
                     'children':{},'backend_locks':{}}
        instance={'id':'execution','session':'ses_preserved','backend':'local','state':'failed','generation':0,
                  'station':{'directory':str(self.workspace),'tools':[]},'fingerprint':'creation'}
        request={'id':'queued-original','instance':'execution','state':'queued','mode':'inject',
                 'text':'Generated queued request, never started.','fingerprint':'original-input','created_at':1}
        with store.transaction(runtime_root) as db:
            store.put(db,'instances','execution',instance)
            store.put(db,'requests',request['id'],request)
        controls=[]
        async def runtime(state,path,body=None):
            if path=='backends':return {'local':backend}
            if path=='instances/execution/status':
                with contextlib.closing(store.connect(runtime_root)) as db:return execution_status.snapshot(db,'execution')
            if path=='instances/execution/control':
                await lower.control(lower_state,'execution',body['action'],body['id'])
                with contextlib.closing(store.connect(runtime_root)) as db:
                    controls.append((body['action'],store.require(db,'requests',request['id'])))
                with contextlib.closing(store.connect(runtime_root)) as db:
                    return {'status': execution_status.snapshot(db,'execution')}
            if path=='instances/execution/binding':return lower.rebind(lower_state,'execution',body)
            if path=='instances/execution':
                with contextlib.closing(store.connect(runtime_root)) as db:return store.require(db,'instances','execution')
            raise AssertionError('unexpected generated runtime path '+path)
        with patch.object(service,'runtime',runtime),patch.object(lower,'ensure_worker'):
            result=await service.change_backend(self.state,'agent',{'id':'repair-queued','backend':'local','station':station['id']})
        self.assertEqual(result['station'],station['id'])
        self.assertEqual([action for action,_ in controls],['stop','resume'])
        self.assertEqual(controls[0][1]['state'],'cancelled')
        self.assertTrue(controls[0][1]['cancelled_by_stop'])
        restored=controls[1][1]
        self.assertEqual(restored['id'],request['id'])
        self.assertEqual(restored['state'],'queued')
        self.assertEqual(restored['text'],request['text'])
        self.assertEqual(restored['fingerprint'],request['fingerprint'])
        self.assertFalse(restored['recovery'])
        with contextlib.closing(store.connect(runtime_root)) as db:
            self.assertEqual(store.require(db,'instances','execution')['session'],'ses_preserved')
            self.assertEqual(len(store.all_records(db,'requests')),1)

    async def test_queued_input_on_active_identity_allows_cross_backend_rebind_and_preserves_input(self):
        from cointos_scheduler import service as lower, store, execution_status
        station = {'id': 'fixed-cross', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', station['id'], station)
        runtime_root = store.initialize(Path(self.temp.name) / 'runtime-cross')
        local_a = {'mode': 'request', 'location': 'local', 'url': 'http://generated-a.invalid/v1', 'model': 'gen-a'}
        local_b = {'mode': 'request', 'location': 'local', 'url': 'http://generated-b.invalid/v1', 'model': 'gen-b'}
        lower_state = {'root': runtime_root, 'config': {'backends': {'local': local_a, 'local_b': local_b}, 'poll_seconds': .01},
                       'children': {}, 'backend_locks': {}}
        instance = {'id': 'execution', 'session': 'ses_preserved', 'backend': 'local', 'state': 'idle', 'generation': 0,
                    'station': {'directory': str(self.workspace), 'tools': []}, 'fingerprint': 'creation'}
        request = {'id': 'queued-active', 'instance': 'execution', 'state': 'queued', 'mode': 'inject',
                   'text': 'Generated queued request on active idle worker.', 'fingerprint': 'fp-active', 'created_at': 1}
        with store.transaction(runtime_root) as db:
            store.put(db, 'instances', 'execution', instance)
            store.put(db, 'requests', request['id'], request)

        async def runtime(state, path, body=None):
            if path == 'backends':
                return {'local': local_a, 'local_b': local_b}
            if path == 'instances/execution/status':
                with contextlib.closing(store.connect(runtime_root)) as db:
                    return execution_status.snapshot(db, 'execution')
            if path == 'instances/execution/control':
                await lower.control(lower_state, 'execution', body['action'], body['id'])
                with contextlib.closing(store.connect(runtime_root)) as db:
                    return {'status':execution_status.snapshot(db,'execution')}
            if path == 'instances/execution/binding':
                return lower.rebind(lower_state, 'execution', body)
            raise AssertionError('unexpected generated runtime path ' + path)

        with patch.object(service, 'runtime', runtime), patch.object(lower, 'ensure_worker'):
            result = await service.change_backend(self.state, 'agent', {'id': 'cross-rebind', 'backend': 'local_b', 'station': station['id']})
        self.assertEqual(result['backend'], 'local_b')
        self.assertEqual(result['station'], station['id'])
        self.assertEqual(result['state'], 'active')
        with contextlib.closing(store.connect(runtime_root)) as db:
            inst = store.require(db, 'instances', 'execution')
            req = store.require(db, 'requests', request['id'])
        self.assertEqual(inst['backend'], 'local_b')
        self.assertEqual(inst['session'], 'ses_preserved')
        self.assertEqual(req['state'], 'queued')
        self.assertEqual(req['text'], request['text'])
        self.assertFalse(req['recovery'])

    async def test_rebind_allowed_on_user_stopped_and_paused_identities_preserving_holds(self):
        station = {'id': 'fixed-hold', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', station['id'], station)
            ident = dbs.require(db, 'identities', 'agent')
            ident['state'] = 'stopped'
            dbs.put(db, 'identities', 'agent', ident)
        runtime = BindingRuntime('stopped')
        with patch.object(service, 'runtime', runtime):
            stopped_result = await service.change_backend(self.state, 'agent', {'id': 'rebind-stopped', 'backend': 'local', 'station': station['id']})
        self.assertEqual(stopped_result['state'], 'stopped')
        self.assertEqual(stopped_result['station'], station['id'])
        self.assertEqual([data['action'] for path, data in runtime.calls if path.endswith('/control')], ['stop'])

        # Paused identity with no queued inputs preserves explicit pause.
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'agent')
            ident['state'] = 'paused'
            dbs.put(db, 'identities', 'agent', ident)
        paused_calls = []

        async def paused_runtime(state, path, body=None):
            paused_calls.append((path, body))
            if path == 'backends':
                return {'local': {'location': 'local'}}
            if path == 'instances/execution/status':
                return {'phase': 'paused', 'revision': 2, 'requests': [], 'instance': {'id': 'execution', 'state': 'paused', 'backend': 'local'}}
            if path == 'instances/execution/control':
                return {'status': {'phase': body['action'], 'revision': 3, 'requests': [], 'instance': {'id': 'execution', 'state': body['action']}}}
            if path == 'instances/execution/binding':
                return {'id': 'execution', 'backend': body['backend'], 'station': body.get('station', {})}
            raise AssertionError('unexpected path: ' + path)

        with patch.object(service, 'runtime', paused_runtime):
            paused_result = await service.change_backend(self.state, 'agent', {'id': 'rebind-paused', 'backend': 'local', 'station': 'old'})
        self.assertEqual(paused_result['state'], 'paused')
        self.assertEqual([data['action'] for path, data in paused_calls if path.endswith('/control')], ['stop', 'pause'])

        # Deleted identity remains refused.
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'agent')
            ident['state'] = 'deleted'
            dbs.put(db, 'identities', 'agent', ident)
        with patch.object(service, 'runtime', runtime):
            with self.assertRaisesRegex(ValueError, 'deleted'):
                await service.change_backend(self.state, 'agent', {'id': 'rebind-deleted', 'backend': 'local'})

    async def test_runtime_4xx_binding_error_rolls_back_worker_and_restores_active_state(self):
        station = {'id': 'bad-runtime', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        good_station = {'id': 'good-runtime', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', station['id'], station)
            dbs.put(db, 'stations', good_station['id'], good_station)
        runtime = BindingRuntime('idle')
        fail_next = {'binding': True}

        async def flaky_runtime(state, path, body=None):
            if path == 'instances/execution/binding' and fail_next['binding']:
                fail_next['binding'] = False
                raise ValueError('HTTP 400: runtime rejected station config')
            return await runtime(state, path, body)

        with patch.object(service, 'runtime', flaky_runtime):
            with self.assertRaisesRegex(ValueError, 'runtime rejected station config'):
                await service.change_backend(self.state, 'agent', {'id': 'fail-4xx', 'backend': 'local', 'station': station['id']})
            # Identity is restored to active, worker was resumed on rollback, error is durably visible.
            self.assertEqual(self.get('identities', 'agent')['state'], 'active')
            self.assertEqual(runtime.phase, 'idle')
            receipt = self.get('backend_changes', 'fail-4xx')
            self.assertEqual(receipt['state'], 'failed')
            self.assertIn('runtime rejected station config', receipt['error'])
            # Immediate retry with fixed station succeeds without manual intervention.
            recovered = await service.change_backend(self.state, 'agent', {'id': 'retry-good', 'backend': 'local', 'station': good_station['id']})
        self.assertEqual(recovered['station'], good_station['id'])
        self.assertEqual(recovered['state'], 'active')

    async def test_transient_rebind_failure_converges_automatically_on_tick(self):
        station = {'id': 'fixed-tick', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', station['id'], station)
        runtime = BindingRuntime('idle')
        outage = {'down': True}

        async def transient_runtime(state, path, body=None):
            if path == 'instances/execution/binding' and outage['down']:
                raise ConnectionError('generated runtime restart')
            return await runtime(state, path, body)

        with patch.object(service, 'runtime', transient_runtime):
            with self.assertRaises(ConnectionError):
                await service.change_backend(self.state, 'agent', {'id': 'transient-op', 'backend': 'local', 'station': station['id']})
            self.assertEqual(self.get('identities', 'agent')['state'], 'reconfiguring')
            self.assertEqual(self.get('backend_changes', 'transient-op')['state'], 'applying')
            self.assertIn('generated runtime restart', self.get('backend_changes', 'transient-op')['error'])
            outage['down'] = False
            await service.tick(self.state, poll=False, reconcile_runtime=False)
        self.assertEqual(self.get('identities', 'agent')['state'], 'active')
        self.assertEqual(self.get('identities', 'agent')['station'], station['id'])
        self.assertEqual(self.get('backend_changes', 'transient-op')['state'], 'applied')

    async def test_new_rebind_supersedes_stalled_applying_change(self):
        s1 = {'id': 'stalled-station', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        s2 = {'id': 'override-station', 'directory': str(self.workspace), 'tools': [], 'knowledge': False}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', s1['id'], s1)
            dbs.put(db, 'stations', s2['id'], s2)
        runtime = BindingRuntime('idle')

        stalled_wire_id = 'binding_' + dbs.digest([str(self.root), 'execution', 'stalled-op'])[:32]

        async def fail_first(state, path, body=None):
            if path == 'instances/execution/binding' and body['id'] == stalled_wire_id:
                raise ConnectionError('stalled target unreachable')
            return await runtime(state, path, body)

        with patch.object(service, 'runtime', fail_first):
            with self.assertRaises(ConnectionError):
                await service.change_backend(self.state, 'agent', {'id': 'stalled-op', 'backend': 'local', 'station': s1['id']})
            result = await service.change_backend(self.state, 'agent', {'id': 'override-op', 'backend': 'local', 'station': s2['id']})
        self.assertEqual(result['state'], 'active')
        self.assertEqual(result['station'], s2['id'])
        self.assertEqual(self.get('backend_changes', 'stalled-op')['state'], 'superseded')
        self.assertEqual(self.get('backend_changes', 'override-op')['state'], 'applied')

    async def test_station_validation_and_missing_global_tree_raise_value_error(self):
        with self.assertRaisesRegex(ValueError, 'station directory must exist'):
            service.validate_station_fields({'id': 'missing', 'directory': str(self.workspace / 'nope')}, require_directory=True)
        with self.assertRaisesRegex(ValueError, 'station tools'):
            service.validate_station_fields({'id': 'bad-tools', 'directory': str(self.workspace), 'tools': 'read'}, require_directory=True)
        with self.assertRaisesRegex(ValueError, 'station mcp'):
            service.validate_station_fields({'id': 'bad-mcp', 'directory': str(self.workspace), 'mcp': ['bad']}, require_directory=True)
        bad_state = {**self.state, 'config': {'global_tree': str(self.workspace / 'missing-global')}}
        with self.assertRaisesRegex(ValueError, 'global_tree'):
            service.station_binding(bad_state, {'directory': str(self.workspace), 'tools': [], 'knowledge': True}, 'execution', self.private)

    async def test_identity_create_rejects_local_only_before_mutation_and_recovers_transient_outage(self):
        local_station = {'id': 'local-only', 'directory': str(self.workspace), 'tools': [], 'knowledge': False, 'local_only': True}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', local_station['id'], local_station)
        created = []
        mode = {'fail': None}

        async def create_runtime(state, path, body=None):
            if path == 'capabilities':
                return {'execution_protocol': 2, 'input_modes': ['inject', 'queue'], 'execution_status_versions': [1], 'control_protocol': 1}
            if path == 'backends':
                return {'local': {'location': 'local'}, 'hosted': {'location': 'hosted'}}
            if path == 'instances':
                if mode['fail'] == '4xx':
                    raise ValueError('HTTP 400: invalid runtime option')
                if mode['fail'] == 'transient':
                    raise ConnectionError('runtime restarting')
                created.append(body['id'])
                return body
            if path.startswith('instances/') and path.endswith('/status'):
                ident = path.split('/')[1]
                if ident not in created:
                    raise ValueError('HTTP 404: instance not found')
                return {'instance': {'id': ident, 'state': 'idle'},
                        'phase': 'idle', 'revision': 1, 'requests': []}
            raise AssertionError('unexpected path: ' + path)

        with patch.object(service, 'runtime', create_runtime), patch.object(service, 'init_knowledge', lambda folder: folder / '.knowledge'), patch.object(service.event_context, 'register', lambda *a, **k: None):
            # Local-only station + hosted backend rejected before DB mutation.
            with self.assertRaisesRegex(ValueError, 'local inference'):
                await service.identity_create(self.state, {'id': 'local-fail', 'station': 'local-only', 'backend': 'hosted'})
            self.assertIsNone(self.get('identities', 'local-fail'))

            # Permanent 4xx runtime rejection cleans up uncommitted creating record so retry succeeds.
            mode['fail'] = '4xx'
            with self.assertRaisesRegex(ValueError, 'invalid runtime option'):
                await service.identity_create(self.state, {'id': 'clean-4xx', 'station': 'local-only', 'backend': 'local'})
            self.assertIsNone(self.get('identities', 'clean-4xx'))

            # Transient outage leaves creating record and tick() reconciles it to active.
            mode['fail'] = 'transient'
            with self.assertRaises(ConnectionError):
                await service.identity_create(self.state, {'id': 'recover-create', 'station': 'local-only', 'backend': 'local'})
            self.assertEqual(self.get('identities', 'recover-create')['state'], 'creating')
            mode['fail'] = None
            await service.tick(self.state, poll=False, reconcile_runtime=False)
            self.assertEqual(self.get('identities', 'recover-create')['state'], 'active')
            self.assertIsNotNone(self.get('subscriptions', 'messages.recover-create'))

    async def test_startup_sync_survives_missing_backend_and_unreachable_runtime(self):
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'agent')
            ident['backend'] = 'removed-backend'
            dbs.put(db, 'identities', 'agent', ident)
        runtime_state = {'down': True}

        async def sync_runtime(state, path, body=None):
            if runtime_state['down']:
                raise ConnectionError('runtime not started yet')
            if path == 'backends':
                return {'local': {'location': 'local'}}
            if path == 'capabilities':
                return {'lifecycle_push_versions': []}
            raise AssertionError('unexpected path: ' + path)

        with patch.object(service, 'runtime', sync_runtime):
            await service.sync_runtime_metadata(self.state)
            self.assertFalse(self.state['runtime_synced'])
            self.assertFalse(self.get('service_status', 'runtime_sync')['ok'])
            runtime_state['down'] = False
            await service.tick(self.state, poll=False, reconcile_runtime=False)
            self.assertTrue(self.state['runtime_synced'])
            self.assertTrue(self.get('service_status', 'runtime_sync')['ok'])
            # Missing backend recorded visibly instead of crashing startup.
            self.assertIn('removed-backend', self.get('identities', 'agent')['runtime_config_error'])
