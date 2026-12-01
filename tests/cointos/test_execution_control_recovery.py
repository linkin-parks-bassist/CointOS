"""Generated recovery & control-path tests for cointos.execution and service.py."""
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web, ClientSession
from cointos import execution, service, storage as dbs
from cointos_scheduler import execution_status as rt_status, service as rt_service, store as rt_store


class ExecutionControlRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='generated-exec-recovery-')
        self.root = dbs.initialize(Path(self.tmp.name) / 'events')
        self.workspace = Path(self.tmp.name) / 'workspace'
        self.workspace.mkdir()
        self.global_tree = Path(self.tmp.name) / 'global'
        self.global_tree.mkdir()
        self.private = self.root / 'identities' / 'alice' / '.knowledge'
        self.private.mkdir(parents=True)
        self.state = {
            'root': self.root,
            'url': 'http://generated.invalid',
            'token': 'generated-token',
            'config': {'global_tree': str(self.global_tree), 'poll_seconds': 0.05},
            'closing': False,
            'source_locks': {},
            'source_tasks': {},
            'delivery_lock': asyncio.Lock(),
        }
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages', 'delivery_mode': 'inject', 'recipient_field': 'payload.to'})
            dbs.put(db, 'streams', 'agent.jobs', {'id': 'agent.jobs'})
            dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
            dbs.put(db, 'stations', 'desk', {'id': 'desk', 'directory': str(self.workspace), 'tools': [], 'knowledge': False})
            dbs.put(db, 'identities', 'alice', {
                'id': 'alice', 'instance': 'exec_alice', 'state': 'active', 'station': 'desk',
                'backend': 'local', 'backend_location': 'local', 'compaction': True,
                'private_tree': str(self.private), 'publish': ['*'],
                'definition': {'id': 'alice', 'station': 'desk', 'backend': 'local'},
            })
            dbs.put(db, 'actors', 'exec_alice', {'execution': 'exec_alice', 'identity': 'alice', 'ephemeral': False})

    def tearDown(self):
        self.tmp.cleanup()

    def _get(self, kind, key):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dbs.get(db, kind, key)

    async def test_real_runtime_absent_execution_status_is_404(self):
        app=rt_service.application(Path(self.tmp.name)/'absent-runtime',{'backends':{}},'http://placeholder')
        runner=web.AppRunner(app)
        await runner.setup()
        try:
            site=web.TCPSite(runner,'127.0.0.1',0)
            await site.start()
            port=site._server.sockets[0].getsockname()[1]
            async with ClientSession() as http:
                async with http.get(f'http://127.0.0.1:{port}/instances/absent/status',
                    headers={'Authorization':'Bearer '+app['service']['token']}) as response:
                    self.assertEqual(response.status,404)
        finally:
            await runner.cleanup()

    async def test_stale_control_sequence_self_heals_against_real_runtime_control(self):
        """When runtime control_versions is ahead of local control_intents, control() self-heals instead of deadlocking."""
        rt_root = rt_store.initialize(Path(self.tmp.name) / 'runtime')
        lower = {'root': rt_root, 'config': {'backends': {'local': {'location': 'local'}}}, 'children': {}, 'backend_locks': {}}
        with rt_store.transaction(rt_root) as db:
            rt_store.put(db, 'instances', 'exec_alice', {
                'id': 'exec_alice', 'state': 'idle', 'backend': 'local', 'generation': 1,
                'station': {'directory': str(self.workspace)}, 'fingerprint': 'fp',
            })
            # Simulate runtime sequence already at 42 while upper DB starts at 1.
            order_key = rt_store.digest(['exec_alice', dbs.digest(str(self.root))])
            rt_store.put(db, 'control_versions', order_key, {'sequence': 42})

        async def real_rt(svc, path, body=None):
            if path == 'instances/exec_alice/control':
                await rt_service.control(lower, 'exec_alice', body['action'], body['id'], body.get('authority'), body.get('sequence'))
                with contextlib.closing(rt_store.connect(rt_root)) as db:
                    return {'command': body['id'], 'status': rt_status.snapshot(db, 'exec_alice')}
            if path.startswith('instances/exec_alice/status'):
                authority = path.partition('?authority=')[2] or None
                with contextlib.closing(rt_store.connect(rt_root)) as db:
                    return rt_status.snapshot(db, 'exec_alice', authority)
            raise AssertionError(path)

        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','alice');owner['state']='paused';dbs.put(db,'identities','alice',owner)
        observed = await execution.control(self.state, 'exec_alice', 'pause', 'cmd-heal', real_rt, identity='alice')
        self.assertEqual(observed['phase'], 'paused')
        intent = self._get('control_intents', 'cmd-heal')
        self.assertEqual(intent['state'], 'applied')
        self.assertEqual(intent['sequence'],43)
        self.assertEqual(intent['authority'],dbs.digest(str(self.root)))
        self.assertNotIn('error', intent)

    async def test_stale_rebase_does_not_revive_superseded_intent(self):
        with dbs.transaction(self.root) as db:
            owner=dbs.require(db,'identities','alice');owner['state']='paused'
            dbs.put(db,'identities','alice',owner)
        calls=[]
        async def api(svc,path,body=None):
            calls.append((path,body))
            if path.endswith('/control'):
                raise ValueError('stale control sequence')
            if '/status?authority=' in path:
                with dbs.transaction(self.root) as db:
                    owner=dbs.require(db,'identities','alice');owner['state']='stopped'
                    dbs.put(db,'identities','alice',owner)
                    execution.stage_control(db,self.state,'exec_alice','stop','newer-stop','alice')
                return {'control_sequence':42}
            raise AssertionError(path)
        with self.assertRaisesRegex(ValueError,'superseded'):
            await execution.control(self.state,'exec_alice','pause','old-pause',api,'alice')
        self.assertEqual(self._get('control_intents','old-pause')['state'],'superseded')
        self.assertEqual(self._get('control_intents','newer-stop')['state'],'pending')
        self.assertEqual(sum(path.endswith('/control') for path,_ in calls),1)

    async def test_transient_4xx_keeps_intent_pending_and_converges_while_deleted_is_refused(self):
        """Transient HTTP 404/429/408 never permanently marks control_intents refused; deleted still refuses resume."""
        attempts = {'pause': 0}

        async def flaky_api(svc, path, body=None):
            if path == 'instances/exec_alice/control':
                if body['action'] == 'pause':
                    attempts['pause'] += 1
                    if attempts['pause'] == 1:
                        raise ValueError('HTTP 404: instance booting')
                    return {'status': {'instance': {'id': 'exec_alice', 'state': 'paused'}, 'phase': 'paused', 'revision': 2, 'requests': []}}
                if body['action'] == 'resume':
                    raise ValueError('HTTP 400: instance is deleted')
            raise AssertionError(path)

        with self.assertRaisesRegex(ValueError, 'HTTP 404'):
            await execution.control(self.state, 'exec_alice', 'pause', 'cmd-404', flaky_api, identity='alice')
        pending = self._get('control_intents', 'cmd-404')
        self.assertEqual(pending['state'], 'pending')
        self.assertIn('HTTP 404', pending['error'])

        await execution.reconcile_controls(self.state, flaky_api)
        self.assertEqual(self._get('control_intents', 'cmd-404')['state'], 'applied')

        # Explicit deletion boundary: resume on deleted instance IS refused.
        with self.assertRaisesRegex(ValueError, 'deleted'):
            await execution.control(self.state, 'exec_alice', 'resume', 'cmd-del', flaky_api, identity='alice')
        self.assertEqual(self._get('control_intents', 'cmd-del')['state'], 'refused')

    async def test_control_identity_stages_durably_when_runtime_down_and_converges_on_tick(self):
        """Explicit user pause/stop/resume commits durable intent even if runtime is unreachable, then converges on tick()."""
        online = {'up': False}
        rt_phase = {'phase': 'idle', 'rev': 1}

        async def mock_rt(svc, path, body=None):
            if not online['up']:
                raise ConnectionError('runtime offline')
            if path.startswith('events?'):
                return []
            if path == 'instances/exec_alice/control':
                rt_phase['rev'] += 1
                rt_phase['phase'] = {'pause': 'paused', 'resume': 'idle', 'stop': 'stopped', 'delete': 'deleted'}[body['action']]
                return {'status': {'instance': {'id': 'exec_alice', 'state': rt_phase['phase']}, 'phase': rt_phase['phase'], 'revision': rt_phase['rev'], 'requests': []}}
            if path == 'instances/exec_alice/status':
                return {'instance': {'id': 'exec_alice', 'state': rt_phase['phase']}, 'phase': rt_phase['phase'], 'revision': rt_phase['rev'], 'requests': []}
            raise AssertionError(path)

        with patch.object(service, 'runtime', mock_rt):
            with self.assertRaises(ConnectionError):
                await service.control_identity(self.state, 'alice', 'pause', 'op-pause-offline')
            # Intent and desired state were durably staged despite runtime outage.
            self.assertEqual(self._get('identities', 'alice')['state'], 'paused')
            self.assertEqual(self._get('control_intents', 'op-pause-offline')['state'], 'pending')

            online['up'] = True
            await service.tick(self.state, poll=False)
            self.assertEqual(self._get('control_intents', 'op-pause-offline')['state'], 'applied')
            self.assertEqual(rt_phase['phase'], 'paused')

            # Explicit deletion still prevents resurrection.
            await service.control_identity(self.state, 'alice', 'delete', 'op-del')
            with self.assertRaisesRegex(ValueError, 'deleted'):
                await service.control_identity(self.state, 'alice', 'resume', 'op-revive')

    async def test_resume_exhausted_unpaused_identity_converges_without_refusal(self):
        async def exhausted_rt(svc, path, body=None):
            if path == 'instances/exec_alice/control':
                raise ValueError('HTTP 400: instance is exhausted; respawn a new instance')
            if path == 'instances/exec_alice/status':
                return {'instance': {'id': 'exec_alice', 'state': 'exhausted', 'exhausted': True}, 'phase': 'exhausted', 'revision': 7, 'requests': []}
            raise AssertionError(path)

        with patch.object(service, 'runtime', exhausted_rt):
            res = await service.control_identity(self.state, 'alice', 'resume', 'op-res-exh')
        self.assertEqual(res['desired_state'], 'active')
        self.assertEqual(self._get('control_intents', 'op-res-exh')['state'], 'applied')

    async def test_reconcile_identities_recovers_crash_mid_identity_create(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'bob', {
                'id': 'bob', 'instance': 'exec_bob', 'state': 'creating', 'station': 'desk',
                'backend': 'local', 'backend_location': 'local', 'compaction': True,
                'private_tree': str(self.private), 'publish': ['*'],
                'definition': {'id': 'bob', 'station': 'desk', 'backend': 'local'},
            })
        created = []

        async def mock_rt(svc, path, body=None):
            if path.startswith('events?'):
                return []
            if path == 'instances/exec_bob/status':
                raise ValueError('HTTP 404: not yet created')
            if path == 'instances':
                created.append(body['id'])
                return {'id': body['id'], 'state': 'idle'}
            raise AssertionError(path)

        with patch.object(service, 'runtime', mock_rt):
            await service.tick(self.state, poll=False)
        self.assertEqual(created, ['exec_bob'])
        self.assertEqual(self._get('identities', 'bob')['state'], 'active')
        self.assertIsNotNone(self._get('subscriptions', 'messages.bob'))

    async def test_reconcile_backend_changes_recovers_crash_mid_rebind(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'desk2', {'id': 'desk2', 'directory': str(self.workspace), 'tools': [], 'knowledge': False})
            ident = dbs.require(db, 'identities', 'alice')
            ident['state'] = 'reconfiguring'
            dbs.put(db, 'identities', 'alice', ident)
            dbs.put(db, 'backend_changes', 'chg-1', {
                'id': 'chg-1', 'identity': 'alice', 'instance': 'exec_alice',
                'backend': 'local', 'station': 'desk2', 'station_changed': True,
                'previous': 'local', 'state': 'applying',
            })
        calls = []

        async def mock_rt(svc, path, body=None):
            calls.append((path, body))
            if path.startswith('events?'):
                return []
            if path == 'backends':
                return {'local': {'location': 'local'}}
            if path == 'instances/exec_alice/control':
                return {'status': {'instance': {'id': 'exec_alice', 'state': 'idle'}, 'phase': 'idle', 'revision': 3, 'requests': []}}
            if path == 'instances/exec_alice/binding':
                return {'id': 'exec_alice', 'backend': body['backend'], 'station': body.get('station')}
            raise AssertionError(path)

        with patch.object(service, 'runtime', mock_rt):
            await service.tick(self.state, poll=False)
        self.assertEqual(self._get('identities', 'alice')['state'], 'active')
        self.assertEqual(self._get('identities', 'alice')['station'], 'desk2')
        self.assertEqual(self._get('backend_changes', 'chg-1')['state'], 'applied')
        self.assertTrue(any(p == 'instances/exec_alice/binding' and 'station' in b for p, b in calls))

    async def test_reconcile_spawns_completes_crashed_spawn_and_never_revives_cancelled_job(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'job_recover', {
                'id': 'job_recover', 'parent': 'alice', 'origin': 'job_recover', 'station': 'desk',
                'backend': 'local', 'compaction': True, 'admission': 'creating', 'request': 'req_1',
                'options': {'priority': 0, 'weight': 1, 'backend':'local', 'station':{'id':'desk','directory':str(self.workspace),'tools':[],'knowledge':False}}, 'input': {'id': 'req_1', 'text': 'hello', 'mode': 'inject'},
            })
            dbs.put(db, 'ephemera', 'job_cancelled', {
                'id': 'job_cancelled', 'parent': 'alice', 'origin': 'job_cancelled', 'station': 'desk',
                'backend': 'local', 'compaction': True, 'admission': 'creating', 'request': 'req_2',
                'options': {'priority': 0, 'weight': 1, 'backend':'local', 'station':{'id':'desk','directory':str(self.workspace),'tools':[],'knowledge':False}}, 'input': {'id': 'req_2', 'text': 'do not revive', 'mode': 'inject'},
            })
        submitted_inputs = []
        instances = {'job_cancelled': {'id': 'job_cancelled', 'state': 'stopped'}}

        async def mock_rt(svc, path, body=None):
            if path.startswith('events?'):
                return []
            if path == 'backends':return {'local':{'location':'local'}}
            if path == 'instances':
                instances[body['id']] = {'id': body['id'], 'state': 'idle'}
                return instances[body['id']]
            if path.endswith('/status'):
                ident = path.split('/')[1]
                if ident not in instances:
                    raise ValueError('HTTP 404: not found')
                st = instances[ident]['state']
                return {'instance': dict(instances[ident]), 'phase': st, 'revision': 1, 'requests': []}
            if path.endswith('/inputs'):
                ident = path.split('/')[1]
                submitted_inputs.append(ident)
                return {'id': body['id'], 'state': 'queued'}
            if path.endswith('/events'):
                return []
            raise AssertionError(path)

        with patch.object(service, 'runtime', mock_rt):
            await service.tick(self.state, poll=False)
        self.assertEqual(submitted_inputs, ['job_recover'])
        self.assertEqual(self._get('ephemera', 'job_recover')['admission'], 'accepted')
        self.assertEqual(self._get('ephemera', 'job_cancelled')['admission'], 'cancelled')

    async def test_require_runtime_accepts_superset_input_modes_and_newer_control_protocol(self):
        async def newer_rt(svc, path, body=None):
            self.assertEqual(path, 'capabilities')
            return {
                'execution_protocol': 3,
                'input_modes': ['inject', 'queue', 'stream'],
                'execution_status_versions': [1, 2],
                'control_protocol': 2,
            }

        with patch.object(service, 'runtime', newer_rt):
            caps = await service.require_runtime(self.state)
        self.assertEqual(caps['control_protocol'], 2)

    async def test_get_ephemera_tolerates_single_missing_runtime_job(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'job_ok', {'id': 'job_ok', 'parent': 'alice', 'request': 'r1'})
            dbs.put(db, 'ephemera', 'job_missing', {'id': 'job_missing', 'parent': 'alice', 'request': 'r2'})

        async def partial_rt(svc, path, body=None):
            if path == 'instances/job_ok/status':
                return {'instance': {'id': 'job_ok'}, 'phase': 'running', 'revision': 4, 'requests': []}
            raise LookupError('execution job_missing not found')

        app = web.Application()
        app['service'] = self.state
        app.router.add_route('*', '/{tail:.*}', service.handle)
        with patch.object(service, 'runtime', partial_rt):
            from tests.cointos.test_events import start
            from aiohttp import ClientSession
            runner, url = await start(app)
            try:
                async with ClientSession() as http:
                    async with http.get(url + '/ephemera', headers={'Authorization': 'Bearer generated-token'}) as resp:
                        self.assertEqual(resp.status, 200)
                        items = {item['id']: item for item in await resp.json()}
                self.assertEqual(items['job_ok']['state'], 'running')
                self.assertEqual(items['job_missing']['state'], 'unknown')
                self.assertIn('not found', items['job_missing']['runtime_error'])
            finally:
                await runner.cleanup()

    async def test_startup_succeeds_when_runtime_initially_down_and_recovers_when_up(self):
        rt_token = Path(self.tmp.name) / 'rt.token'
        rt_token.write_text('rt-secret')
        app_root = Path(self.tmp.name) / 'app_state'
        online = {'up': False}

        async def booting_rt(svc, path, body=None):
            if not online['up']:
                raise ConnectionError('runtime still starting')
            if path == 'backends':
                return {'local': {'location': 'local'}}
            if path == 'capabilities':
                return {'lifecycle_push_versions': []}
            if path.startswith('events?'):
                return []
            return {}

        app = service.application(app_root, {
            'scheduler_url': 'http://generated.invalid',
            'scheduler_token_file': str(rt_token),
            'poll_seconds': 0.02,
            'runtime_push': False,
        }, 'http://generated.invalid')

        with patch.object(service, 'runtime', booting_rt):
            runner = web.AppRunner(app)
            await runner.setup()
            try:
                # Booted without crashing even though runtime was offline.
                self.assertFalse(app['service']['runtime_synced'])
                with contextlib.closing(dbs.connect(app_root)) as db:
                    status = dbs.get(db, 'service_status', 'runtime_sync')
                self.assertIsNotNone(status)
                self.assertFalse(status['ok'])

                # Once runtime comes online, background loop automatically syncs metadata.
                online['up'] = True
                for _ in range(30):
                    if app['service'].get('runtime_synced'):
                        break
                    await asyncio.sleep(0.02)
                self.assertTrue(app['service']['runtime_synced'])
            finally:
                await runner.cleanup()


if __name__ == '__main__':
    unittest.main()
