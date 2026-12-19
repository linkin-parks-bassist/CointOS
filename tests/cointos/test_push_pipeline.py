"""End-to-end push lifecycle SSE -> ordinary parent outbox delivery tests."""
import pytest
import asyncio
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import web
from cointos import job_lifecycle, service, storage as dbs
from cointos_scheduler import (
    execution_status,
    lifecycle_push,
    service as runtime_service,
    store as runtime_store,
)
from tests.cointos.test_events import start, seed_global_procedure


def _commit_independent(root, owner, kind, data):
    """Commit a durable runtime event via an independent SQLite WAL connection."""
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


class UpperPushFeedPipelineTest(unittest.IsolatedAsyncioTestCase):
    """Tests production cointos push_loop + ordinary parent outbox with poll_seconds=999
    against an isolated runtime HTTP status + real lifecycle_push SSE adapter."""

    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix='generated-push-upper-')
        self.addCleanup(self.tmpdir.cleanup)
        self.root = Path(self.tmpdir.name)
        self.work = self.root / 'workspace'
        self.work.mkdir()
        self.global_dir = self.work / 'global' / '.knowledge'
        self.global_dir.mkdir(parents=True)
        seed_global_procedure(self.global_dir)

        self.rt_root = runtime_store.initialize(self.root / 'runtime-state')
        self.rt_token = 'disposable-runtime-token'
        self.rt_token_file = self.root / 'runtime-token'
        self.rt_token_file.write_text(self.rt_token)

        self.rt_service = {
            'root': self.rt_root,
            'token': self.rt_token,
            'config': {'poll_seconds': 999, 'heartbeat_seconds': 999},
            'closing': False,
        }
        self.instances = {}
        self.requests = {}
        self.outputs = {}
        self.runtime_calls = []
        self.sse_requests = []
        self.revision = 0
        self.input_committed = asyncio.Event()

        async def handle_runtime(request):
            self.assertEqual(request.headers.get('Authorization'), 'Bearer ' + self.rt_token)
            path = request.path.strip('/').split('/')
            if path == ['events'] and request.query.get('follow') == '1':
                self.sse_requests.append({
                    'query': dict(request.query),
                    'last_event_id': request.headers.get('Last-Event-ID'),
                })
                return await lifecycle_push.stream_events(request, self.rt_service)

            body = await request.json() if request.can_read_body else None
            self.runtime_calls.append((request.method, path, body))

            if path == ['capabilities']:
                return web.json_response({
                    'context_versions': [1],
                    'execution_protocol': 2,
                    'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1],
                    'control_protocol': 1,
                    'lifecycle_push_versions': [1],
                })
            if path == ['backends']:
                return web.json_response({'fixture': {'location': 'hosted'}})
            if path == ['instances'] and request.method == 'POST':
                ident = body['id']
                self.instances.setdefault(ident, {**body, 'state': 'idle'})
                return web.json_response(self.instances[ident])
            if len(path) == 2 and path[0] == 'instances':
                return web.json_response(self.instances[path[1]])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'status':
                ident = path[1]
                if ident not in self.instances:
                    return web.json_response({'error':'not found'},status=404)
                instance = self.instances[ident]
                reqs = list(self.requests.get(ident, {}).values())
                self.revision += 1
                observed = {
                    'instance': instance,
                    'requests': reqs,
                    'revision': self.revision,
                    'phase': execution_status.derive_phase(instance, reqs),
                }
                return web.json_response(observed)
            if len(path) == 3 and path[0] == 'instances' and path[2] in ('inputs', 'requests'):
                ident = path[1]
                if body is None:
                    return web.json_response(list(self.requests.get(ident, {}).values()))
                records = self.requests.setdefault(ident, {})
                records.setdefault(body['id'], {**body, 'state': 'queued'})
                self.input_committed.set()
                return web.json_response(records[body['id']])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'stop':
                self.instances[path[1]]['state'] = 'stopped'
                return web.json_response({'ok': True})
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'events':
                return web.json_response(self.outputs.get(path[1], []))
            return web.json_response({'ok': True})

        async def rt_cleanup(app):
            self.rt_service['closing'] = True
            lifecycle_push.close_watcher(self.rt_service)

        rt_app = web.Application()
        rt_app.router.add_route('*', '/{tail:.*}', handle_runtime)
        rt_app.on_shutdown.append(rt_cleanup)
        self.rt_runner, self.rt_url = await start(rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)

        def disposable_knowledge(directory):
            path = directory / '.knowledge'
            path.mkdir(parents=True, exist_ok=True)
            return path

        self.kt_env = patch.dict(os.environ, {'KT_CONFIG': str(self.work / 'kt-roots.json')})
        self.kt_env.start()
        self.addCleanup(self.kt_env.stop)

        self.init_k_patch = patch.object(service, 'init_knowledge', side_effect=disposable_knowledge)
        self.init_k_patch.start()
        self.addCleanup(self.init_k_patch.stop)
        # This fixture measures push delivery, not external KT process startup.
        self.startup_patch = patch.object(service.knowledge, 'startup', return_value='Generated push-fixture guidance.')
        self.startup_patch.start()
        self.addCleanup(self.startup_patch.stop)

        self.events_app = service.application(
            self.root / 'events-state',
            {
                'poll_seconds': 999, 'lifecycle_reconnect_seconds': 0.005, 'push_retry_seconds': 0.01,
                'scheduler_url': self.rt_url,
                'scheduler_token_file': str(self.rt_token_file),
                'global_tree': str(self.global_dir),
            },
            'http://placeholder',
        )
        self.events_runner, self.events_url = await start(self.events_app)
        self.events_app['service']['url'] = self.events_url
        self.addAsyncCleanup(self.events_runner.cleanup)
        self.state = self.events_app['service']

        service.save_object(self.state, 'stations', {'id': 'desk', 'directory': str(self.work), 'tools': ['read']})
        await service.identity_create(
            self.state,
            {'id': 'parent', 'station': 'desk', 'backend': 'fixture', 'context': 'Generated parent identity'},
        )
        self.parent_exec = service.execution(self.state, 'identity:parent')

    async def _wait_sse_connected(self, count=1, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.sse_requests) >= count and lifecycle_push.get_watcher(self.rt_service)._subscribers:
                return
            await asyncio.sleep(0.001)
        self.fail(f'expected at least {count} SSE connections, got {len(self.sse_requests)}')

    async def test_job_completion_delivered_to_parent_outbox_promptly_without_tick(self):
        self.assertTrue(self.state.get('push_enabled'))
        await self._wait_sse_connected(1)

        job = await service.spawn(
            self.state,
            'parent',
            'Generated job brief for push delivery.',
            'push-job-1',
            backend='fixture', configuration={'notify_parent': True},
        )
        job_id = job['id']
        sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})
        stream = job_lifecycle.stream_name({'id': job_id, 'origin': job_id})

        # Transition job to complete in runtime and emit durable lifecycle events via WAL.
        self.instances[job_id]['state'] = 'complete'
        for req in self.requests.get(job_id, {}).values():
            req['state'] = 'complete'
        self.outputs[job_id] = [
            {'kind': 'output', 'data': {'output': {'type': 'session.result', 'messages': []}}},
        ]

        emitted_at = time.monotonic()
        req_id = next(iter(self.requests[job_id]))
        await asyncio.to_thread(_commit_independent, self.rt_root, job_id, 'request.complete', {'id': req_id})
        complete_seq = await asyncio.to_thread(
            _commit_independent, self.rt_root, job_id, 'instance.complete', {'id': job_id},
        )

        # Verify ordinary parent outbox delivery completes in <1s without any /tick request.
        delivered = None
        deadline = emitted_at + 2.0
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(self.state['root'])) as db:
                rows = [
                    dict(row)
                    for row in db.execute(
                        "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.target=? AND e.type='ephemeral.complete'",
                        (sub_id, 'parent'),
                    )
                ]
            if rows and any(row['status'] == 'accepted' for row in rows):
                delivered = rows
                break
            await asyncio.sleep(0.001)
        elapsed = time.monotonic() - emitted_at

        self.assertIsNotNone(delivered, 'expected job completion delivery in parent outbox')
        self.assertLess(elapsed, 1.0, f'expected prompt push delivery <1s without /tick, took {elapsed:.3f}s')
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]['status'], 'accepted')

        for _ in range(100):
            with contextlib.closing(dbs.connect(self.state['root'])) as db:
                lifecycle_events=dbs.events(db,stream);cursor=dbs.get(db,'runtime_cursors','push')
            if cursor and cursor['after']>=complete_seq:break
            await asyncio.sleep(.001)
        self.assertEqual(sum(e['type']=='ephemeral.complete' for e in lifecycle_events),1)
        self.assertGreaterEqual(cursor['after'],complete_seq)

        parent_inputs = [
            body
            for method, path, body in self.runtime_calls
            if method == 'POST' and path == ['instances', self.parent_exec, 'inputs']
        ]
        self.assertEqual(len(parent_inputs), 1)
        self.assertIn('Job completed', json.dumps(parent_inputs[0]))

    async def test_self_refresh_completion_push_admits_continuation_without_new_event(self):
        await self._wait_sse_connected(1)
        actor = {'identity': 'parent', 'execution': self.parent_exec, 'ephemeral': False}
        accepted = await service.tool(self.state, actor, 'refresh_context',
                                      {'id': 'generated-handoff', 'handoff': 'Resume generated step 2.'})
        self.assertTrue(accepted['accepted'])
        self.input_committed.clear()
        await asyncio.to_thread(_commit_independent, self.rt_root, self.parent_exec,
                                'native.turn.complete', {'id': 'generated-turn'})
        await asyncio.wait_for(self.input_committed.wait(), 2)
        with contextlib.closing(dbs.connect(self.state['root'])) as db:
            identity = dbs.require(db, 'identities', 'parent')
        successor = identity['instance']
        self.assertNotEqual(successor, self.parent_exec)
        continuation = list(self.requests[successor].values())
        self.assertEqual(len(continuation), 1)
        self.assertIn('Resume generated step 2.', continuation[0]['text'])
        self.assertEqual(self.instances[self.parent_exec]['state'], 'stopped')

    async def test_no_duplicate_notifications_after_feed_reconnect(self):
        self.assertTrue(self.state.get('push_enabled'))
        await self._wait_sse_connected(1)

        job = await service.spawn(
            self.state,
            'parent',
            'Generated job brief for reconnect idempotency.',
            'push-job-reconnect',
            backend='fixture', configuration={'notify_parent': True},
        )
        job_id = job['id']
        sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})
        stream = job_lifecycle.stream_name({'id': job_id, 'origin': job_id})

        self.instances[job_id]['state'] = 'complete'
        for req in self.requests.get(job_id, {}).values():
            req['state'] = 'complete'
        req_id = next(iter(self.requests[job_id]))
        await asyncio.to_thread(_commit_independent, self.rt_root, job_id, 'request.complete', {'id': req_id})
        complete_seq = await asyncio.to_thread(
            _commit_independent, self.rt_root, job_id, 'instance.complete', {'id': job_id},
        )

        # Wait for initial prompt delivery.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(self.state['root'])) as db:
                rows = [
                    dict(row)
                    for row in db.execute(
                        "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.target=? AND d.status=? AND e.type='ephemeral.complete'",
                        (sub_id, 'parent', 'accepted'),
                    )
                ]
                cursor = dbs.get(db, 'runtime_cursors', 'push')
            if rows and cursor and cursor['after'] >= complete_seq:
                break
            await asyncio.sleep(0.001)
        else:
            self.fail('initial job completion delivery did not complete in time')

        # Force SSE disconnect by closing the active lifecycle watcher; feed must reconnect cleanly.
        lifecycle_push.close_watcher(self.rt_service)
        await self._wait_sse_connected(2, timeout=3.0)

        # Verify reconnect carried the durable cursor (after & Last-Event-ID).
        second_req = self.sse_requests[1]
        self.assertGreaterEqual(int(second_req['query']['after']), complete_seq)
        self.assertEqual(second_req['last_event_id'], second_req['query']['after'])

        # Emit a follow-up lifecycle record on the same completed job after reconnect
        # to prove the reconnected stream is active and still does not duplicate completion.
        followup_seq = await asyncio.to_thread(
            _commit_independent, self.rt_root, job_id, 'instance.stop', {'id': job_id},
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with contextlib.closing(dbs.connect(self.state['root'])) as db:
                cursor = dbs.get(db, 'runtime_cursors', 'push')
            if cursor and cursor['after'] >= followup_seq:
                break
            await asyncio.sleep(0.001)
        else:
            self.fail('reconnected feed did not advance cursor past follow-up event')

        with contextlib.closing(dbs.connect(self.state['root'])) as db:
            lifecycle_events = dbs.events(db, stream)
            deliveries = [
                dict(row)
                for row in db.execute(
                    "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.target=? AND e.type='ephemeral.complete'",
                    (sub_id, 'parent'),
                )
            ]
        self.assertEqual(sum(e['type']=='ephemeral.complete' for e in lifecycle_events), 1)
        self.assertEqual(len(deliveries), 1)
        self.assertEqual(deliveries[0]['status'], 'accepted')

        parent_inputs = [
            body
            for method, path, body in self.runtime_calls
            if method == 'POST' and path == ['instances', self.parent_exec, 'inputs']
        ]
        self.assertEqual(len(parent_inputs), 1)


@pytest.mark.slow
class RealRuntimeEventsPushPipelineTest(unittest.IsolatedAsyncioTestCase):
    """Full production pipeline: real cointos-scheduler (poll_seconds=999) + real cointos
    (poll_seconds=999) + scripted OpenAI fixture provider + native generated workspace."""

    @unittest.skipUnless(
        (Path.home() / '.opencode/bin/opencode').is_file(),
        'native OpenCode unavailable',
    )
    async def test_real_runtime_and_events_deliver_job_completion_promptly_and_without_duplicates_after_reconnect(self):
        with tempfile.TemporaryDirectory(prefix='generated-push-real-') as directory:
            root = Path(directory)
            workspace = root / 'workspace'
            workspace.mkdir()
            global_dir = workspace / 'global'
            global_dir.mkdir()
            (global_dir / '.knowledge').mkdir()
            seed_global_procedure(global_dir / '.knowledge')

            provider_trace=[]
            async def upstream(request):
                body=await request.json()
                provider_trace.append([item.get('role') for item in body['messages']])
                last_user=max((i for i,item in enumerate(body['messages']) if item.get('role')=='user'),default=-1)
                if not any(item.get('role')=='tool' for item in body['messages'][last_user+1:]):
                    code='const own=await tools["knowledgetrees"].read({address:"local:where/am/i.md"}); if(JSON.stringify(own).includes("Your parent is ")) return await tools["cointos"].complete_job({result:"Generated job complete."}); return "Generated parent notification observed";'
                    delta={'role':'assistant','tool_calls':[{'index':0,'id':'call_explicit_finish','type':'function','function':{'name':'execute','arguments':json.dumps({'code':code})}}]}
                    finish='tool_calls'
                else:
                    delta={'role':'assistant','content':'Generated turn complete.'};finish='stop'
                chunk = {
                    'id': 'chatcmpl-push-fixture',
                    'object': 'chat.completion.chunk',
                    'created': 1,
                    'model': 'fixture',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}],
                }
                end = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]}
                payload = (
                    'data: ' + json.dumps(chunk) + '\n\n'
                    + 'data: ' + json.dumps(end) + '\n\n'
                    + 'data: [DONE]\n\n'
                )
                return web.Response(text=payload, content_type='text/event-stream')

            provider_app = web.Application()
            provider_app.router.add_post('/v1/chat/completions', upstream)
            provider_runner, provider_url = await start(provider_app)

            runtime_config = {
                'poll_seconds': 999,
                'heartbeat_seconds': 999,
                'backends': {
                    'fixture': {
                        'mode': 'request',
                        'location': 'hosted',
                        'url': provider_url + '/v1',
                        'model': 'fixture',
                        'context': 32768,
                        'output': 1024,
                    }
                },
            }
            runtime_app = runtime_service.application(root / 'runtime', runtime_config, 'http://placeholder')
            runtime_runner, scheduler_url = await start(runtime_app)
            runtime_app['service']['url'] = scheduler_url
            runtime_store.atomic_json(
                root / 'runtime/controller.json',
                {'url': scheduler_url, 'config': runtime_app['service']['config']},
            )

            events_app = service.application(
                root / 'events',
                {
                    'poll_seconds': 999,
                    'scheduler_url': scheduler_url,
                    'scheduler_token_file': str(root / 'runtime/token'),
                    'global_tree': str(global_dir / '.knowledge'),
                },
                'http://placeholder',
            )
            event_runner, event_url = await start(events_app)
            events_app['service']['url'] = event_url
            state = events_app['service']

            try:
                self.assertTrue(state.get('push_enabled'))
                with patch.dict(os.environ, {'KT_CONFIG': str(workspace / 'kt-roots.json')}):
                    service.save_object(state, 'stations', {'id': 'fixture', 'directory': str(workspace), 'tools': []})
                    await service.identity_create(
                        state,
                        {'id': 'parent', 'station': 'fixture', 'backend': 'fixture', 'context': 'Generated parent'},
                    )
                    parent_exec = service.execution(state, 'identity:parent')
                    job = await service.spawn(
                        state,
                        'parent',
                        'Generated native push job.',
                        'real-push-job-1',
                        backend='fixture', configuration={'notify_parent': True},
                    )
                    job_id = job['id']
                    sub_id = job_lifecycle.subscription_name({'id': job_id, 'origin': job_id})
                    stream = job_lifecycle.stream_name({'id': job_id, 'origin': job_id})

                    # Wait for the real native job worker to commit durable instance.complete.
                    complete_event = None
                    boot_deadline = time.monotonic() + 30.0
                    while time.monotonic() < boot_deadline:
                        with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                            complete_event = next(
                                (e for e in runtime_store.events(db, job_id) if e['kind'] == 'instance.complete'),
                                None,
                            )
                        if complete_event is not None:
                            break
                        await asyncio.sleep(0.02)
                    self.assertIsNotNone(complete_event, 'real native job did not reach instance.complete in time')
                    completed_observed_at = time.monotonic()

                    # Verify push SSE delivers completion to ordinary parent outbox in <1s without /tick.
                    delivered = None
                    push_deadline = completed_observed_at + 2.0
                    while time.monotonic() < push_deadline:
                        with contextlib.closing(dbs.connect(state['root'])) as db:
                            rows = [
                                dict(row)
                                for row in db.execute(
                                    "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.target=? AND d.status=? AND e.type='ephemeral.complete'",
                                    (sub_id, 'parent', 'accepted'),
                                )
                            ]
                        if rows:
                            delivered = rows
                            break
                        await asyncio.sleep(0.01)
                    elapsed = time.monotonic() - completed_observed_at

                    self.assertIsNotNone(delivered, 'expected job completion delivery in parent outbox')
                    self.assertLess(elapsed, 1.0, f'expected prompt push delivery <1s without /tick, took {elapsed:.3f}s')
                    self.assertEqual(len(delivered), 1)

                    with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                        parent_reqs_before = [
                            r for r in runtime_store.all_records(db, 'requests') if r['instance'] == parent_exec and 'Job completed' in r.get('text','')
                        ]
                    self.assertEqual(len(parent_reqs_before), 1)

                    # Force SSE feed disconnect & reconnect on the real runtime; verify no duplicate notification.
                    lifecycle_push.close_watcher(runtime_app['service'])
                    await asyncio.sleep(0.4)
                    followup_seq = await asyncio.to_thread(
                        _commit_independent, root / 'runtime', job_id, 'instance.stop', {'id': job_id},
                    )
                    reconnect_deadline = time.monotonic() + 3.0
                    while time.monotonic() < reconnect_deadline:
                        with contextlib.closing(dbs.connect(state['root'])) as db:
                            cursor = dbs.get(db, 'runtime_cursors', 'push')
                        if cursor and cursor['after'] >= followup_seq:
                            break
                        await asyncio.sleep(0.02)
                    else:
                        self.fail('real push_loop did not reconnect and advance cursor')

                    with contextlib.closing(dbs.connect(state['root'])) as db:
                        lifecycle_events = dbs.events(db, stream)
                        deliveries_after = [
                            dict(row)
                            for row in db.execute(
                                "SELECT d.* FROM deliveries d JOIN events e ON e.id=d.event WHERE d.subscription=? AND d.target=? AND e.type='ephemeral.complete'",
                                (sub_id, 'parent'),
                            )
                        ]
                    with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                        parent_reqs_after = [
                            r for r in runtime_store.all_records(db, 'requests') if r['instance'] == parent_exec and 'Job completed' in r.get('text','')
                        ]
                    self.assertEqual(sum(e['type']=='ephemeral.complete' for e in lifecycle_events), 1)
                    self.assertEqual(len(deliveries_after), 1)
                    self.assertEqual(len(parent_reqs_after), 1)

                    # Restore the completed native conversation into a waiting incarnation.
                    parent_actor={'identity':'parent','execution':parent_exec,'ephemeral':False}
                    predecessor=await service.runtime(state,'instances/'+job_id+'/transcript')
                    revived=await service.tool(state,parent_actor,'revive_ephemeral',{'id':job_id,'operation':'native-revival'})
                    new=revived['id']
                    self.assertNotEqual(new,job_id)
                    deadline=time.monotonic()+20
                    while time.monotonic()<deadline:
                        status=await service.runtime(state,'instances/'+new+'/status')
                        if status['instance'].get('history_imported'):
                            break
                        await asyncio.sleep(.03)
                    else:self.fail('retained native history did not import')
                    self.assertEqual(status['phase'],'waiting')
                    imported=await service.runtime(state,'instances/'+new+'/transcript')
                    self.assertEqual(imported['data']['messages'][:len(predecessor['data']['messages'])],
                        predecessor['data']['messages'])
                    # Public publication must wake the single outbox owner even with poll999.
                    await service.tool(state,parent_actor,'send_message',{'to':job_id,'text':'Revived native follow-up','id':'native-revival-wake'})
                    deadline=time.monotonic()+20
                    while time.monotonic()<deadline:
                        status=await service.runtime(state,'instances/'+new+'/status')
                        if status['phase']=='complete':break
                        await asyncio.sleep(.03)
                    else:
                        with contextlib.closing(dbs.connect(state['root'])) as db:
                            diagnostics=[dict(row) for row in db.execute('SELECT status,error FROM deliveries')]
                        self.fail('revived native job did not explicitly complete: '+str({'phase':status['phase'],'state':status['instance']['state'], 'requests':[{k:r.get(k) for k in ('id','state','last_error','error')} for r in status['requests']],'deliveries':diagnostics,'provider_roles':provider_trace}))
                    self.assertEqual(status['instance']['result'],'Generated job complete.')
                    with contextlib.closing(runtime_store.connect(root/'runtime')) as db:
                        self.assertEqual(runtime_store.require(db,'instances',job_id)['result'],'Generated job complete.')
                        inputs=[r for r in runtime_store.all_records(db,'requests') if r['instance']==new]
                        self.assertEqual(len(inputs),1)
            finally:
                await event_runner.cleanup()
                with contextlib.closing(runtime_store.connect(root / 'runtime')) as db:
                    instances = runtime_store.all_records(db, 'instances')
                for instance in instances:
                    with contextlib.suppress(Exception):
                        await runtime_service.control(runtime_app['service'], instance['id'], 'delete')
                await runtime_runner.cleanup()
                await provider_runner.cleanup()


if __name__ == '__main__':
    unittest.main()
