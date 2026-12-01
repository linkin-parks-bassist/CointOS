"""Generated resilience tests for spawning.py + service.spawn + child lifecycle convergence."""
import asyncio
import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from cointos import job_lifecycle, knowledge, service, storage as dbs
from cointos_scheduler import execution_status, lifecycle_push, store as runtime_store
from tests.cointos.test_events import start


def _commit_runtime_event(root, owner, kind, data):
    db = sqlite3.connect(Path(root) / 'state.sqlite3', timeout=30)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        seq = runtime_store.emit(db, owner, kind, data)
        db.commit()
        return seq
    finally:
        db.close()


class SpawnResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix='generated-spawn-resilience-')
        self.addCleanup(self.tmpdir.cleanup)
        self.root = Path(self.tmpdir.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.protected = self.root / 'protected'
        self.protected.mkdir()
        self.global_tree = self.root / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)

        self.rt_root = runtime_store.initialize(self.root / 'runtime-state')
        self.rt_token = 'generated-runtime-token'
        self.rt_token_file = self.root / 'runtime-token'
        self.rt_token_file.write_text(self.rt_token)
        self.rt_service = {
            'root': self.rt_root,
            'token': self.rt_token,
            'config': {'poll_seconds': 999, 'heartbeat_seconds': 999, 'push_retry_seconds': 0.01},
            'closing': False,
        }

        self.backends = {'local_a': {'location': 'local'}, 'cloud': {'location': 'hosted'}}
        self.instances = {}
        self.requests = {}
        self.outputs = {}
        self.runtime_calls = []
        self.fail_instances_count = 0
        self.fail_inputs_count = 0
        self.fail_status_ids = {}
        self.on_instance_created = None
        self.revision = 0
        self.push_enabled_cap = True

        async def handle_runtime(request):
            path = request.path.strip('/').split('/')
            if path == ['events'] and request.query.get('follow') == '1':
                return await lifecycle_push.stream_events(request, self.rt_service)
            body = await request.json() if request.can_read_body else None
            self.runtime_calls.append((request.method, path, body))

            if path == ['capabilities']:
                caps = {
                    'context_versions': [1],
                    'execution_protocol': 2,
                    'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1],
                    'control_protocol': 1,
                }
                if self.push_enabled_cap:
                    caps['lifecycle_push_versions'] = [1]
                return web.json_response(caps)
            if path == ['backends']:
                return web.json_response(self.backends)
            if path == ['events']:
                return web.json_response([])
            if path == ['instances'] and request.method == 'POST':
                if self.fail_instances_count > 0:
                    self.fail_instances_count -= 1
                    return web.json_response({'error': 'simulated runtime 503 on instance create'}, status=503)
                ident = body['id']
                old = self.instances.get(ident)
                if old and old != {**old, **body}:
                    return web.json_response({'error': 'different instance settings'}, status=400)
                self.instances.setdefault(ident, {**body, 'state': 'idle'})
                if self.on_instance_created is not None:
                    cb = self.on_instance_created
                    self.on_instance_created = None
                    cb(ident)
                return web.json_response(self.instances[ident])
            if len(path) == 2 and path[0] == 'instances':
                if path[1] not in self.instances:
                    return web.json_response({'error': 'unknown instance'}, status=404)
                return web.json_response(self.instances[path[1]])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'status':
                ident = path[1]
                remaining = self.fail_status_ids.get(ident, 0)
                if remaining > 0:
                    self.fail_status_ids[ident] = remaining - 1
                    return web.json_response({'error': 'simulated transient 503 on status'}, status=503)
                if ident not in self.instances:
                    return web.json_response({'error': 'unknown instance'}, status=404)
                instance = self.instances[ident]
                reqs = list(self.requests.get(ident, {}).values())
                self.revision += 1
                return web.json_response({
                    'instance': instance,
                    'requests': reqs,
                    'revision': self.revision,
                    'phase': execution_status.derive_phase(instance, reqs),
                })
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'inputs':
                if self.fail_inputs_count > 0:
                    self.fail_inputs_count -= 1
                    return web.json_response({'error': 'simulated runtime 503 on input'}, status=503)
                ident = path[1]
                records = self.requests.setdefault(ident, {})
                records.setdefault(body['id'], {**body, 'state': 'queued'})
                return web.json_response(records[body['id']])
            if len(path) == 3 and path[0] == 'instances' and path[2] in ('pause', 'resume', 'stop'):
                ident = path[1]
                if ident in self.instances:
                    self.instances[ident]['state'] = {'pause': 'paused', 'resume': 'idle', 'stop': 'stopped'}[path[2]]
                return web.json_response({'ok': True})
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'control':
                ident = path[1]
                instance = self.instances[ident]
                action = body['action']
                instance['state'] = {'pause': 'paused', 'resume': 'idle', 'stop': 'stopped', 'delete': 'deleted'}[action]
                reqs = list(self.requests.get(ident, {}).values())
                self.revision += 1
                observed = {
                    'instance': instance,
                    'requests': reqs,
                    'revision': self.revision,
                    'phase': execution_status.derive_phase(instance, reqs),
                }
                return web.json_response({'command': body['id'], 'status': observed})
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'events':
                return web.json_response(self.outputs.get(path[1], []))
            return web.json_response({'ok': True})

        rt_app = web.Application()
        rt_app.router.add_route('*', '/{tail:.*}', handle_runtime)
        self.rt_runner, self.rt_url = await start(rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)

        # Mock knowledge bootstrap/startup so isolated source-only sandbox needs no host kt binary.
        def fake_init(directory):
            p = Path(directory) / '.knowledge'
            p.mkdir(parents=True, exist_ok=True)
            return p

        def fake_bootstrap(directory, text, global_tree=None):
            p = fake_init(directory)
            leaf = p / 'where' / 'am' / 'i.md'
            leaf.parent.mkdir(parents=True, exist_ok=True)
            if not leaf.exists():
                leaf.write_text(text or 'generated')
            return p

        def fake_startup(directory, config, global_tree=None):
            return 'generated startup instructions'

        self.patches = [
            patch.object(service, 'init_knowledge', side_effect=fake_init),
            patch.object(knowledge, 'bootstrap', side_effect=fake_bootstrap),
            patch.object(knowledge, 'startup', side_effect=fake_startup),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

        await self._start_controller()
        await self.post('/stations', {'id': 'desk', 'directory': str(self.work), 'tools': ['read']})
        await self.post('/stations', {'id': 'vault', 'directory': str(self.protected), 'tools': ['read']})
        await self.post('/identities', {
            'id': 'parent',
            'station': 'desk',
            'backend': 'local_a',
            'spawn_stations': ['vault'],
            'context': 'Generated parent identity',
        })

    async def _start_controller(self, poll_seconds=999):
        config = {
            'scheduler_url': self.rt_url,
            'scheduler_token_file': str(self.rt_token_file),
            'global_tree': str(self.global_tree),
            'poll_seconds': poll_seconds, 'push_retry_seconds': 0.01,
            'protected_roots': [{'path': str(self.protected), 'allowed_identity': 'authorized_only'}],
        }
        self.app = service.application(self.root / 'state', config, 'http://placeholder')
        self.runner, self.url = await start(self.app)
        self.app['service']['url'] = self.url
        self.svc = self.app['service']
        self.headers = {'Authorization': 'Bearer ' + self.svc['token']}

    async def _restart_controller(self, poll_seconds=999):
        await self.runner.cleanup()
        await self._start_controller(poll_seconds=poll_seconds)

    async def asyncTearDown(self):
        # The fixture uses a deliberately long heartbeat. Close its SSE watcher
        # before AppRunner cleanup rather than waiting for the server timeout.
        self.rt_service['closing']=True
        lifecycle_push.close_watcher(self.rt_service)
        if getattr(self, 'runner', None) is not None:
            await self.runner.cleanup()

    async def post(self, path, body, headers=None, status=200):
        async with self.http.post(self.url + path, json=body, headers=headers or self.headers) as resp:
            data = await resp.json()
            self.assertEqual(resp.status, status, data)
            return data

    async def get(self, path, status=200):
        async with self.http.get(self.url + path, headers=self.headers) as resp:
            data = await resp.json()
            self.assertEqual(resp.status, status, data)
            return data

    async def test_validation_failures_leave_zero_zombie_half_state(self):
        # 1. include_history=True when parent has no event_history policy
        with self.assertRaisesRegex(ValueError, 'event-history'):
            await service.spawn(self.svc, 'parent', 'Need history', 'op-hist', include_history=True)
        # 2. protected_roots denial on vault station
        with self.assertRaisesRegex(ValueError, 'protected path grant'):
            await service.spawn(self.svc, 'parent', 'Need vault', 'op-vault', station_id='vault')
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            self.assertEqual(dbs.objects(db, 'ephemera'), [])
            ephemeral_actors = [a for a in dbs.objects(db, 'actors') if a.get('ephemeral')]
            self.assertEqual(ephemeral_actors, [])

        # 3. Stopped parent refuses spawn before DB commit
        await self.post('/identities/parent/stop', {'id': 'stop-parent'})
        with self.assertRaisesRegex(ValueError, 'stopped'):
            await service.spawn(self.svc, 'parent', 'After stop', 'op-stopped')
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            self.assertEqual(dbs.objects(db, 'ephemera'), [])

    async def test_idempotent_packet_recovery_after_crash_before_db_commit(self):
        op = 'crash-after-packet'
        ident = service.execution(self.svc, 'ephemeral:parent:' + op)
        req_id = 'job_' + dbs.digest(['parent', op])[:32]
        event_path = self.svc['root'] / 'ephemera' / ident / 'events' / (req_id + '.json')
        event_path.parent.mkdir(parents=True, exist_ok=True)
        # Simulate an earlier crashed attempt that wrote events/<req>.json with an older timestamp/seq
        event_path.write_text(json.dumps({
            'id': req_id, 'seq': 1, 'at': 123456.0,
            'stream': 'agent.jobs', 'type': 'job.requested',
            'publisher': 'parent', 'payload': {'text': 'Generated task'},
        }, ensure_ascii=False, indent=2) + '\n')
        job = await service.spawn(self.svc, 'parent', 'Generated task', op)
        self.assertEqual(job['id'], ident)
        self.assertEqual(job['admission'], 'accepted')

    async def test_creating_half_state_converges_automatically_after_restart(self):
        # Fail /instances on first call -> durable creating record in DB, no runtime instance
        self.fail_instances_count = 1
        with self.assertRaises(ValueError):
            await service.spawn(self.svc, 'parent', 'Survive crash', 'op-restart-1')
        ident = service.execution(self.svc, 'ephemeral:parent:op-restart-1')
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', ident)
            self.assertEqual(rec['admission'], 'creating')
            self.assertIsNotNone(rec.get('input'))

        # GET /ephemera must not crash while a job is in creating half-state
        listed = await self.get('/ephemera')
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['state'], 'unknown')
        self.assertEqual(listed[0]['admission'], 'creating')

        # Restart controller and run tick -> job must automatically converge to accepted!
        await self._restart_controller()
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', ident)
            self.assertEqual(rec['admission'], 'accepted')
        self.assertIn(ident, self.instances)
        self.assertIn(rec['request'], self.requests.get(ident, {}))

    async def test_creating_half_state_after_instance_before_inputs_converges(self):
        self.fail_inputs_count = 1
        with self.assertRaises(ValueError):
            await service.spawn(self.svc, 'parent', 'Survive input 503', 'op-input-503')
        ident = service.execution(self.svc, 'ephemeral:parent:op-input-503')
        self.assertIn(ident, self.instances)
        self.assertEqual(self.requests.get(ident, {}), {})

        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', ident)
            self.assertEqual(rec['admission'], 'accepted')
            self.assertIsNone(dbs.get(db, 'job_observation_errors', ident))
        self.assertEqual(len(self.requests[ident]), 1)

    async def test_stale_default_backend_unfreezes_on_creating_retry_while_accepted_keeps_original(self):
        # Accepted job keeps original backend on idempotent retry
        accepted = await service.spawn(self.svc, 'parent', 'Already accepted', 'op-accepted')
        self.assertEqual(accepted['backend'], 'local_a')

        # Creating job with unpinned backend fails before instance creation
        self.fail_instances_count = 1
        with self.assertRaises(ValueError):
            await service.spawn(self.svc, 'parent', 'Unpinned creating', 'op-unfreeze')
        creating_id = service.execution(self.svc, 'ephemeral:parent:op-unfreeze')

        # Swap local_a -> local_b
        self.backends = {'local_b': {'location': 'local'}, 'cloud': {'location': 'hosted'}}

        # Accepted job retry still returns original 'local_a'
        again = await service.spawn(self.svc, 'parent', 'Already accepted', 'op-accepted')
        self.assertEqual(again['backend'], 'local_a')

        # Creating job automatically re-resolves to 'local_b' on tick and succeeds!
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', creating_id)
            self.assertEqual(rec['admission'], 'accepted')
            self.assertEqual(rec['backend'], 'local_b')
        self.assertEqual(self.instances[creating_id]['backend'], 'local_b')

    async def test_concurrent_parent_pause_holds_child_and_parent_resume_auto_admits(self):
        # Pause parent right after child runtime instance is created, before /inputs
        def pause_parent_in_db(_ident):
            with dbs.transaction(self.svc['root']) as db:
                p = dbs.require(db, 'identities', 'parent')
                p['state'] = 'paused'
                dbs.put(db, 'identities', 'parent', p)

        self.on_instance_created = pause_parent_in_db
        with self.assertRaisesRegex(ValueError, 'parent hold retained'):
            await service.spawn(self.svc, 'parent', 'Held job', 'op-held')
        ident = service.execution(self.svc, 'ephemeral:parent:op-held')

        # While parent is paused, tick respects the explicit user hold
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', ident)
            self.assertEqual(rec['admission'], 'creating')
            self.assertTrue(rec.get('held'))
        self.assertEqual(self.requests.get(ident, {}), {})

        # User resumes parent -> next tick automatically unholds and admits the child!
        await self.post('/identities/parent/resume', {'id': 'resume-parent'})
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            rec = dbs.require(db, 'ephemera', ident)
            self.assertEqual(rec['admission'], 'accepted')
            self.assertFalse(rec.get('held', False))
        self.assertEqual(len(self.requests[ident]), 1)

    async def test_push_loop_does_not_skip_cursor_on_transient_observation_error(self):
        await self._restart_controller(poll_seconds=0.1)
        job = await service.spawn(self.svc, 'parent', 'Push retry job', 'op-push-retry')
        job_id = job['id']
        req_id = job['request']
        sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})

        # Mark complete in runtime, but fail the FIRST /status observation with 503
        self.instances[job_id]['state'] = 'complete'
        self.requests[job_id][req_id]['state'] = 'complete'
        self.fail_status_ids[job_id] = 1
        seq = await asyncio.to_thread(_commit_runtime_event, self.rt_root, job_id, 'instance.complete', {'id': job_id})

        # Must recover automatically and deliver ephemeral.complete to parent outbox!
        deadline = time.monotonic() + 4.0
        delivered = []
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(self.svc['root'])) as db:
                delivered = [
                    dict(r) for r in db.execute(
                        "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.status='accepted' AND e.type='ephemeral.complete'",
                        (sub_id,),
                    )
                ]
                cursor = dbs.get(db, 'runtime_cursors', 'push')
            if delivered and cursor and cursor['after'] >= seq:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(len(delivered), 1)
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            self.assertIsNone(dbs.get(db, 'job_observation_errors', job_id))

    async def test_reconnect_converges_completed_child_if_push_missed_event(self):
        await self._restart_controller(poll_seconds=0.05)
        self.assertTrue(self.svc.get('push_enabled'))
        job = await service.spawn(self.svc, 'parent', 'Missed SSE job', 'op-missed-sse')
        job_id = job['id']
        sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})

        # Complete in runtime WITHOUT emitting any SSE event
        self.instances[job_id]['state'] = 'complete'
        self.requests[job_id][job['request']]['state'] = 'complete'
        await self._restart_controller(poll_seconds=0.05)

        deadline = time.monotonic() + 3.0
        delivered = []
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(self.svc['root'])) as db:
                delivered = [
                    dict(r) for r in db.execute(
                        "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.status='accepted' AND e.type='ephemeral.complete'",
                        (sub_id,),
                    )
                ]
            if delivered:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(len(delivered), 1)

    async def test_cancelled_and_stopped_evaluators_and_jobs_publish_terminal_results(self):
        # 1. Cancelled non-evaluator job publishes to agent.jobs and agent.lifecycle
        job = await service.spawn(self.svc, 'parent', 'Cancel me', 'op-cancel')
        job_id = job['id']
        self.instances[job_id]['state'] = 'stopped'
        self.requests[job_id][job['request']]['state'] = 'cancelled'
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            job_events = dbs.events(db, 'agent.jobs')
            self.assertTrue(any(e['payload'].get('execution') == job_id for e in job_events))

        # 2. Stopped evaluator resolves pending evaluation & delivery to indeterminate
        await self.post('/streams', {'id': 'signals'})
        await self.post('/streams', {'id': 'confirmed'})
        await self.post('/subscriptions', {
            'id': 'cond-sub', 'stream': 'signals', 'target': 'parent',
            'condition': 'Is the signal real?', 'result_stream': 'confirmed',
        })
        await self.post('/events', {'stream': 'signals', 'type': 'sig.new', 'payload': {'v': 1}, 'id': 'sig-1'})
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            evals = dbs.objects(db, 'evaluations')
            self.assertEqual(len(evals), 1)
            ev_id = evals[0]['id']
            deliv = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (evals[0]['delivery'],)).fetchone())
            self.assertEqual(deliv['status'], 'evaluating')
        # Stop evaluator without reporting
        self.instances[ev_id]['state'] = 'stopped'
        for r in self.requests.get(ev_id, {}).values():
            r['state'] = 'cancelled'
        await self.post('/tick', {})
        with contextlib.closing(dbs.connect(self.svc['root'])) as db:
            ev = dbs.require(db, 'evaluations', ev_id)
            self.assertEqual(ev['outcome'], 'indeterminate')
            deliv = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (ev['delivery'],)).fetchone())
            self.assertEqual(deliv['status'], 'indeterminate')


if __name__ == '__main__':
    unittest.main()
