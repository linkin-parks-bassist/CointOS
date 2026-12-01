"""Focused qualification tests for semantic subscriptions, scheduled instruction retention,
source replacement, and active local injection using generated fixtures and loopback fakes."""
import asyncio
import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from cointos import knowledge, service, sources as pollers, storage as dbs
from cointos_scheduler import service as runtime_service, store as runtime_store, worker as runtime_worker


async def start_app(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, 'http://127.0.0.1:' + str(port)


def fake_bootstrap(directory, text='', global_tree=None):
    directory = Path(directory)
    leaf = directory / '.knowledge' / 'where' / 'am' / 'i.md'
    leaf.parent.mkdir(parents=True, exist_ok=True)
    if not leaf.exists():
        leaf.write_text(text or 'generated identity')


def fake_startup(directory, config, global_tree=None):
    leaf = Path(directory) / '.knowledge' / 'where' / 'am' / 'i.md'
    return leaf.read_text() if leaf.exists() else ''



class FakeRuntimeHarness(unittest.IsolatedAsyncioTestCase):
    """Loopback fake runtime with both hosted and local backends and full reconstruction support."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='generated-remaining-paths-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.global_tree = self.root / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)
        self.token_file = self.root / 'runtime.token'
        self.token_file.write_text('generated-runtime-token')

        self.boot_patch = patch.object(knowledge, 'bootstrap', side_effect=fake_bootstrap)
        self.boot_patch.start()
        self.addCleanup(self.boot_patch.stop)
        self.start_patch = patch.object(knowledge, 'startup', side_effect=fake_startup)
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)

        self.instances = {}
        self.requests = {}
        self.runtime_events = []
        self.transcripts = {}
        self.runtime_calls = []
        self.fail_inputs_for = set()
        self.rev = 0

        async def runtime_handler(request):
            path = request.path.strip('/').split('/')
            body = await request.json() if request.can_read_body else {}
            self.runtime_calls.append((request.method, path, body))
            if path == ['capabilities']:
                return web.json_response({'execution_protocol': 2, 'input_modes': ['inject', 'queue'], 'context_versions': [1], 'job_completion_modes': ['turn', 'explicit'], 'wait_control': 1, 'lifecycle_policy': 1, 'execution_status_versions': [1], 'control_protocol': 1, 'lifecycle_push_versions': [1]})
            if path == ['backends']:
                return web.json_response({
                    'hosted-fixture': {'location': 'hosted', 'model': 'hosted-fixture', 'mode': 'request'},
                    'local-fixture': {'location': 'local', 'model': 'local-fixture', 'mode': 'request', 'default': True},
                })
            if path == ['events']:
                after = int(request.query.get('after', 0))
                return web.json_response([item for item in self.runtime_events if item['seq'] > after])
            if path == ['instances'] and request.method == 'POST':
                self.rev += 1
                inst = {**body, 'state': 'idle', 'revision': self.rev}
                self.instances[body['id']] = inst
                self.requests.setdefault(body['id'], {})
                return web.json_response(inst)
            if len(path) == 2 and path[0] == 'instances' and request.method == 'GET':
                ident = path[1]
                if ident not in self.instances:
                    return web.json_response({'error': 'not found'}, status=404)
                return web.json_response(self.instances[ident])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'status':
                ident = path[1]
                if ident not in self.instances:
                    return web.json_response({'error': 'not found'}, status=404)
                inst = self.instances[ident]
                reqs = list(self.requests.get(ident, {}).values())
                return web.json_response({
                    'instance': inst, 'phase': inst['state'], 'requests': reqs,
                    'revision': inst.get('revision', 1),
                })
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'inputs':
                ident = path[1]
                if ident in self.fail_inputs_for:
                    return web.json_response({'error': 'transient runtime failure'}, status=503)
                self.rev += 1
                req = {**body, 'instance': ident, 'state': 'queued'}
                self.requests.setdefault(ident, {})[body['id']] = req
                self.instances[ident]['state'] = 'queued'
                self.instances[ident]['revision'] = self.rev
                return web.json_response(req)
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'requests':
                return web.json_response(list(self.requests.get(path[1], {}).values()))
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'events':
                return web.json_response([item for item in self.runtime_events if item.get('owner') == path[1]])
            if len(path) == 3 and path[0] == 'instances' and path[2] == 'transcript':
                ident = path[1]
                return web.json_response(self.transcripts.get(ident, {
                    'format': 'opencode.projected.v1',
                    'data': {'info': {'id': ident}, 'messages': [{'role': 'user', 'text': 'generated transcript'}]},
                }))
            if len(path) == 3 and path[0] == 'instances' and path[2] in ('control', 'complete', 'stop', 'pause', 'resume', 'delete'):
                ident = path[1]
                action = body['action'] if path[2] == 'control' else path[2]
                state_map = {'complete': 'complete', 'stop': 'stopped', 'pause': 'paused', 'resume': 'idle', 'delete': 'deleted', 'wait': 'waiting'}
                self.rev += 1
                self.instances[ident]['state'] = state_map[action]
                self.instances[ident]['revision'] = self.rev
                if action == 'complete' and 'result' in body:
                    self.instances[ident]['result'] = body['result']
                status_obj = {
                    'instance': self.instances[ident], 'phase': state_map[action],
                    'requests': list(self.requests.get(ident, {}).values()), 'revision': self.rev,
                }
                return web.json_response({'status': status_obj, **status_obj})
            return web.json_response({'error': 'unexpected path: ' + '/'.join(path)}, status=404)

        rt_app = web.Application()
        rt_app.router.add_route('*', '/{tail:.*}', runtime_handler)
        self.rt_runner, self.rt_url = await start_app(rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)

        self.event_runner = None
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        await self.start_events_service()

        await self.post('/stations', {'id': 'desk', 'directory': str(self.work), 'filesystem_roots': [str(self.work)], 'knowledge': False})
        await self.post('/streams', {'id': 'files'})
        await self.post('/streams', {'id': 'findings'})
        await self.post('/identities', {
            'id': 'reviewer', 'station': 'desk', 'backend': 'hosted-fixture',
            'context': 'Generated reviewer identity', 'publish': ['*'],
        })

    async def start_events_service(self):
        if self.event_runner is not None:
            self.app['service']['closing'] = True
            await self.event_runner.cleanup()
        self.app = service.application(
            self.root / 'events',
            {
                'poll_seconds': 999,
                'scheduler_url': self.rt_url,
                'scheduler_token_file': str(self.token_file),
                'global_tree': str(self.global_tree),
            },
            'http://placeholder',
        )
        self.event_runner, self.url = await start_app(self.app)
        self.app['service']['url'] = self.url
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}

    async def asyncTearDown(self):
        if self.event_runner is not None:
            self.app['service']['closing'] = True
            await self.event_runner.cleanup()
            self.event_runner = None

    def actor_headers(self, identity_or_exec, *, raw_exec=False):
        if raw_exec:
            exec_id = identity_or_exec
        else:
            with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
                exec_id = dbs.require(db, 'identities', identity_or_exec)['instance']
        return {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], exec_id)}

    async def post(self, path, body, headers=None, status=200):
        async with self.http.post(self.url + path, json=body, headers=headers or self.headers) as resp:
            data = await resp.json()
            self.assertEqual(resp.status, status, data)
            return data

    async def get(self, path, headers=None, status=200):
        async with self.http.get(self.url + path, headers=headers or self.headers) as resp:
            data = await resp.json()
            self.assertEqual(resp.status, status, data)
            return data


class TestSemanticSubscriptions(FakeRuntimeHarness):
    async def test_evaluator_uses_ordinary_request_default_local_honors_ceilings_and_evidence_shape(self):
        # Narrowed evaluator station authorized under parent spawn_stations: allows messaging & nested
        # ephemera for evidence gathering while excluding tools outside the station ceiling.
        narrow_tools = ['report_evaluation', 'read_event', 'read_previous_transcript', 'send_message', 'spawn_ephemeral']
        await self.post('/stations', {
            'id': 'narrow-eval', 'directory': str(self.work), 'filesystem_roots': [str(self.work)],
            'knowledge': False, 'tools': ['read'], 'agent_tools': narrow_tools,
        })
        await self.post('/identities', {
            'id': 'scoped-reviewer', 'station': 'desk', 'backend': 'hosted-fixture',
            'spawn_stations': ['narrow-eval'], 'context': 'Generated scoped reviewer', 'publish': ['*'],
        })
        await self.post('/tools/subscribe_events', {
            'streams': ['files'],
            'condition': 'Does the generated report request an action?',
            'result_stream': 'findings',
            'evaluator_station': 'narrow-eval',
        }, self.actor_headers('scoped-reviewer'))
        await self.post('/subscriptions', {'id': 'watch-findings', 'stream': 'findings', 'target': 'scoped-reviewer'})

        candidate = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'path': 'report.txt'}})
        await self.post('/tick', {})

        evaluations = await self.get('/evaluations')
        self.assertEqual(len(evaluations), 1)
        eval_id = evaluations[0]['id']
        reviewer_exec = service.execution(self.app['service'], 'identity:scoped-reviewer')

        # Target is not woken while evaluator is pending.
        self.assertEqual(self.requests.get(reviewer_exec, {}), {})

        # Evaluator runs as ordinary runtime instance/input on default local backend, notify_parent: False.
        self.assertEqual(self.instances[eval_id]['backend'], 'local-fixture')
        self.assertEqual(len(self.requests[eval_id]), 1)
        eval_req = next(iter(self.requests[eval_id].values()))
        self.assertEqual(eval_req['mode'], 'inject')
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            eph = dbs.require(db, 'ephemera', eval_id)
            lifecycle_sub = dbs.get(db, 'subscriptions', 'job.lifecycle.' + eval_id)
        self.assertFalse(eph['notify_parent'])
        self.assertIsNone(lifecycle_sub)
        self.assertEqual(eph['parent_knowledge'], 'read')

        # Evaluator honors configured station ceiling: authorized tools (including send_message and
        # spawn_ephemeral) survive; tools outside the station ceiling are rejected and cannot be widened.
        eval_headers = self.actor_headers(eval_id, raw_exec=True)
        catalog_names = {item['name'] for item in await self.post('/tools/catalog', {}, eval_headers)}
        self.assertEqual(catalog_names, set(narrow_tools))
        for outside_ceiling in ('emit_event', 'schedule_event', 'complete_job'):
            self.assertNotIn(outside_ceiling, catalog_names)
        await self.post('/tools/emit_event', {'stream': 'findings', 'type': 'condition.confirmed', 'payload': {}}, eval_headers, status=400)
        helper = await self.post('/tools/spawn_ephemeral', {'id': 'gather', 'text': 'Inspect generated evidence'}, eval_headers)
        self.assertEqual(helper['parent_job'], eval_id)
        await self.post('/tools/spawn_ephemeral', {'text': 'widen agent tools', 'configuration': {'agent_tools': ['*']}}, eval_headers, status=400)
        await self.post('/tools/spawn_ephemeral', {'text': 'widen native tools', 'configuration': {'tools': ['shell']}}, eval_headers, status=400)

        # Evidence reference shape check rejects empty/blank refs for confirmed findings
        # (shape validation only; does not claim to verify semantic truth).
        for bad_evidence in ([], [{}], [{'path': '', 'quote': '   '}], [None], ['   ']):
            await self.post('/tools/report_evaluation', {'outcome': 'confirmed', 'evidence': bad_evidence}, eval_headers, status=400)
        self.assertEqual(await self.get('/events?stream=findings'), [])
        self.assertEqual(self.requests.get(reviewer_exec, {}), {})

        # Valid confirmed report emits derived event and wakes target.
        await self.post('/tools/report_evaluation', {
            'outcome': 'confirmed',
            'evidence': [{'path': 'report.txt', 'quote': 'Action required'}],
            'finding': 'Action requested',
        }, eval_headers)
        await self.post('/tick', {})
        findings = await self.get('/events?stream=findings')
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]['causation'], candidate['id'])
        self.assertEqual(len(self.requests[reviewer_exec]), 1)

    async def test_evaluator_explicit_configuration_parent_knowledge_and_notify_parent_false_on_respawn(self):
        # Parent identity with explicit tool ceiling; evaluator requests a narrowed subset plus
        # explicit parent_knowledge='read_write' and attempts notify_parent=True.
        parent_ceiling = ['report_evaluation', 'read_event', 'read_previous_transcript', 'send_message', 'spawn_ephemeral']
        requested_tools = ['report_evaluation', 'read_event', 'send_message', 'spawn_ephemeral']
        await self.post('/stations', {
            'id': 'knowledge-desk', 'directory': str(self.work), 'filesystem_roots': [str(self.work)], 'knowledge': True,
        })
        await self.post('/identities', {
            'id': 'bounded-reviewer', 'station': 'knowledge-desk', 'backend': 'hosted-fixture',
            'agent_tools': parent_ceiling, 'context': 'Generated bounded reviewer', 'publish': ['*'],
        })
        await self.post('/subscriptions', {'id': 'watch-bounded-findings', 'stream': 'findings', 'target': 'bounded-reviewer'})
        candidate = await self.post('/events', {'id': 'ev-explicit', 'stream': 'files', 'type': 'changed', 'payload': {'v': 1}})
        eval_meta = {
            'delivery': 'del-explicit', 'target': 'bounded-reviewer', 'condition': 'Check explicit grants',
            'candidate': candidate['id'], 'stream': 'findings', 'type': 'condition.confirmed', 'outcome': 'pending',
        }

        # Requesting a tool beyond the parent ceiling is rejected (never silently widened).
        with self.assertRaisesRegex(ValueError, 'exceed parent grants'):
            await service.spawn(
                self.app['service'], 'bounded-reviewer', 'Evaluate with escalation', 'eval-escalate',
                condition=eval_meta['condition'], event=candidate, evaluation=eval_meta,
                configuration={'agent_tools': [*requested_tools, 'emit_event']},
            )

        # Explicitly requested narrowed grants and authorized parent_knowledge='read_write' survive,
        # while notify_parent: False remains mandatory even when notify_parent=True is requested.
        spawned = await service.spawn(
            self.app['service'], 'bounded-reviewer', 'Evaluate with explicit scope', 'eval-explicit',
            condition=eval_meta['condition'], event=candidate, evaluation=eval_meta,
            configuration={'agent_tools': requested_tools, 'parent_knowledge': 'read_write', 'notify_parent': True},
        )
        old_eval = spawned['id']
        old_headers = self.actor_headers(old_eval, raw_exec=True)
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            eph = dbs.require(db, 'ephemera', old_eval)
            self.assertFalse(eph['notify_parent'])
            self.assertEqual(eph['parent_knowledge'], 'read_write')
            self.assertEqual(eph['options']['agent_tools'], requested_tools)
            self.assertIsNone(dbs.get(db, 'subscriptions', 'job.lifecycle.' + old_eval))

        # Authorized parent_knowledge='read_write' wires native KT parent root and write grant; tools outside requested grants fail.
        binding = self.instances[old_eval]['station']
        parent_tree = (self.app['service']['root'] / 'identities/bounded-reviewer/.knowledge').resolve()
        registry = json.loads(Path(binding['mcp']['knowledgetrees']['environment']['KT_CONFIG']).read_text())
        self.assertEqual(registry['roots']['parent']['path'], str(parent_tree))
        self.assertIn(str(parent_tree), binding['knowledge_read'])
        self.assertIn(str(parent_tree), binding['knowledge_write'])
        await self.post('/tools/emit_event', {'stream': 'findings', 'type': 'condition.confirmed', 'payload': {}}, old_headers, status=400)

        # Exhaust and respawn: even if stored options had notify_parent=True, respawn preserves
        # parent_knowledge='read_write' and narrowed agent_tools while enforcing notify_parent: False.
        with dbs.transaction(self.app['service']['root']) as db:
            stored = dbs.require(db, 'ephemera', old_eval)
            stored['options']['notify_parent'] = True
            dbs.put(db, 'ephemera', old_eval, stored)
        self.rev += 1
        self.instances[old_eval].update(state='exhausted', exhausted=True, revision=self.rev)
        self.runtime_events.append({
            'seq': len(self.runtime_events) + 1, 'owner': old_eval, 'kind': 'context.exhausted', 'at': 1,
            'data': {'session': 'ses-explicit', 'request': 'req-explicit', 'transcript_available': True},
        })
        await self.post('/tick', {})
        await self.post('/tick', {})

        evals = {e['id']: e for e in await self.get('/evaluations')}
        self.assertEqual(evals[old_eval]['outcome'], 'superseded')
        new_eval = evals[old_eval]['successor']
        self.assertEqual(evals[new_eval]['outcome'], 'pending')
        new_headers = self.actor_headers(new_eval, raw_exec=True)
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            new_eph = dbs.require(db, 'ephemera', new_eval)
            self.assertFalse(new_eph['notify_parent'])
            self.assertEqual(new_eph['parent_knowledge'], 'read_write')
            self.assertEqual(new_eph['options']['agent_tools'], requested_tools)
            self.assertIsNone(dbs.get(db, 'subscriptions', 'job.lifecycle.' + new_eval))

        new_catalog = {item['name'] for item in await self.post('/tools/catalog', {}, new_headers)}
        self.assertEqual(new_catalog, set(requested_tools))
        await self.post('/tools/emit_event', {'stream': 'findings', 'type': 'condition.confirmed', 'payload': {}}, new_headers, status=400)
        await self.post('/tools/report_evaluation', {
            'outcome': 'confirmed', 'evidence': [{'path': 'report.txt', 'quote': 'Confirmed after respawn'}],
        }, new_headers)
        await self.post('/tick', {})
        findings = await self.get('/events?stream=findings')
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]['payload']['evaluator'], new_eval)

    async def test_failure_not_met_and_indeterminate_never_wake_or_notify_parent(self):
        await self.post('/tools/subscribe_events', {
            'streams': ['files'], 'condition': 'Check failure/not_met/indeterminate', 'result_stream': 'findings',
        }, self.actor_headers('reviewer'))
        await self.post('/subscriptions', {'id': 'watch-findings', 'stream': 'findings', 'target': 'reviewer'})
        reviewer_exec = service.execution(self.app['service'], 'identity:reviewer')

        # 1. not_met
        ev1 = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'v': 1}})
        await self.post('/tick', {})
        eval1 = (await self.get('/evaluations'))[-1]['id']
        await self.post('/tools/report_evaluation', {'outcome': 'not_met', 'evidence': []}, self.actor_headers(eval1, raw_exec=True))
        await self.post('/tick', {})

        # 2. indeterminate
        ev2 = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'v': 2}})
        await self.post('/tick', {})
        eval2 = [e for e in await self.get('/evaluations') if e['candidate'] == ev2['id']][0]['id']
        await self.post('/tools/report_evaluation', {'outcome': 'indeterminate', 'evidence': []}, self.actor_headers(eval2, raw_exec=True))
        await self.post('/tick', {})

        # 3. evaluator crashes/fails without reporting -> indeterminate, no wake, no derived event
        ev3 = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'v': 3}})
        await self.post('/tick', {})
        eval3 = [e for e in await self.get('/evaluations') if e['candidate'] == ev3['id']][0]['id']
        self.rev += 1
        self.instances[eval3].update(state='failed', revision=self.rev)
        await self.post('/tick', {})

        self.assertEqual(await self.get('/events?stream=findings'), [])
        self.assertEqual(self.requests.get(reviewer_exec, {}), {})
        evals = {e['id']: e for e in await self.get('/evaluations')}
        self.assertEqual(evals[eval1]['outcome'], 'not_met')
        self.assertEqual(evals[eval2]['outcome'], 'indeterminate')
        self.assertEqual(evals[eval3]['outcome'], 'indeterminate')

    async def test_evaluator_restart_reconstruction_and_exhaustion_respawn(self):
        await self.post('/tools/subscribe_events', {
            'streams': ['files'], 'condition': 'Check after restart', 'result_stream': 'findings',
        }, self.actor_headers('reviewer'))
        await self.post('/subscriptions', {'id': 'watch-findings', 'stream': 'findings', 'target': 'reviewer'})
        reviewer_exec = service.execution(self.app['service'], 'identity:reviewer')

        # Candidate arrives -> evaluator spawned -> reconstruct service while pending.
        await self.post('/events', {'id': 'ev-restart', 'stream': 'files', 'type': 'changed', 'payload': {'v': 1}})
        await self.post('/tick', {})
        old_eval = (await self.get('/evaluations'))[0]['id']

        await self.start_events_service()
        await self.post('/tick', {})
        # Reconstruction must not spawn a duplicate evaluator for the evaluating delivery.
        self.assertEqual(len(await self.get('/evaluations')), 1)

        # Now evaluator exhausts context and respawns into a successor.
        self.rev += 1
        self.instances[old_eval].update(state='exhausted', exhausted=True, revision=self.rev)
        self.runtime_events.append({
            'seq': len(self.runtime_events) + 1, 'owner': old_eval, 'kind': 'context.exhausted', 'at': 1,
            'data': {'session': 'ses-eval', 'request': 'req-eval', 'transcript_available': True},
        })
        await self.post('/tick', {})
        await self.post('/tick', {})

        evals = {e['id']: e for e in await self.get('/evaluations')}
        self.assertEqual(evals[old_eval]['outcome'], 'superseded')
        new_eval = evals[old_eval]['successor']
        self.assertEqual(evals[new_eval]['outcome'], 'pending')

        # Respawned evaluator preserves notify_parent: False and existing parent/station ceiling.
        new_headers = self.actor_headers(new_eval, raw_exec=True)
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            new_eph = dbs.require(db, 'ephemera', new_eval)
            self.assertFalse(new_eph['notify_parent'])
            self.assertIsNone(dbs.get(db, 'subscriptions', 'job.lifecycle.' + new_eval))

        # Successor confirms -> single derived event and single target wake.
        await self.post('/tools/report_evaluation', {
            'outcome': 'confirmed',
            'evidence': [{'path': 'report.txt', 'quote': 'Confirmed after respawn'}],
            'finding': 'Confirmed by successor',
        }, new_headers)
        await self.post('/tick', {})
        findings = await self.get('/events?stream=findings')
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]['payload']['evaluator'], new_eval)
        self.assertEqual(len(self.requests[reviewer_exec]), 1)

    async def test_duplicate_changed_evidence_and_rearm(self):
        sub_req = {'streams': ['files'], 'condition': 'Report ready?', 'result_stream': 'findings'}
        sub1 = await self.post('/tools/subscribe_events', sub_req, self.actor_headers('reviewer'))
        sub_id = sub1['subscriptions'][0]['id']
        await self.post('/subscriptions', {'id': 'watch-findings', 'stream': 'findings', 'target': 'reviewer'})
        reviewer_exec = service.execution(self.app['service'], 'identity:reviewer')

        # Duplicate candidate event ID only spawns one evaluator.
        await self.post('/events', {'id': 'cand-1', 'stream': 'files', 'type': 'changed', 'payload': {'rev': 1}})
        await self.post('/events', {'id': 'cand-1', 'stream': 'files', 'type': 'changed', 'payload': {'rev': 1}})
        await self.post('/tick', {})
        evals = await self.get('/evaluations')
        self.assertEqual(len(evals), 1)
        await self.post('/tools/report_evaluation', {'outcome': 'not_met', 'evidence': []}, self.actor_headers(evals[0]['id'], raw_exec=True))
        await self.post('/tick', {})
        self.assertEqual(await self.get('/events?stream=findings'), [])

        # Changed evidence (new candidate event) triggers fresh evaluation and confirms.
        c2 = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'rev': 2}})
        await self.post('/tick', {})
        eval2 = [e for e in await self.get('/evaluations') if e['candidate'] == c2['id']][0]['id']
        await self.post('/tools/report_evaluation', {
            'outcome': 'confirmed', 'evidence': [{'path': 'report.txt', 'rev': 2}], 'finding': 'Ready in rev 2',
        }, self.actor_headers(eval2, raw_exec=True))
        await self.post('/tick', {})
        self.assertEqual(len(await self.get('/events?stream=findings')), 1)
        self.assertEqual(len(self.requests[reviewer_exec]), 1)

        # Disable and rearm: disabled ignores events; rearm reuses same subscription ID without duplicates.
        await self.post('/tools/unsubscribe_events', {'streams': ['files']}, self.actor_headers('reviewer'))
        await self.post('/events', {'id': 'cand-while-off', 'stream': 'files', 'type': 'changed', 'payload': {'rev': 3}})
        await self.post('/tick', {})
        self.assertEqual(len(await self.get('/evaluations')), 2)

        rearmed = await self.post('/tools/subscribe_events', sub_req, self.actor_headers('reviewer'))
        self.assertEqual(rearmed['subscriptions'][0]['id'], sub_id)
        c4 = await self.post('/events', {'stream': 'files', 'type': 'changed', 'payload': {'rev': 4}})
        await self.post('/tick', {})
        eval3 = [e for e in await self.get('/evaluations') if e['candidate'] == c4['id']][0]['id']
        await self.post('/tools/report_evaluation', {
            'outcome': 'confirmed', 'evidence': [{'path': 'report.txt', 'rev': 4}], 'finding': 'Rearmed confirmation',
        }, self.actor_headers(eval3, raw_exec=True))
        await self.post('/tick', {})
        self.assertEqual(len(await self.get('/events?stream=findings')), 2)


class TestScheduledInstructionAndSourceReplacement(FakeRuntimeHarness):
    async def test_scheduled_instruction_cursor_outbox_and_disablement_survive_reconstruction(self):
        now = time.time()
        instruction = 'Retained generated instruction: summarize anomalies'
        scheduled = await self.post('/tools/schedule_event', {
            'id': 'ledger-check', 'at': now + 60, 'message': instruction,
        }, self.actor_headers('reviewer'))
        self.assertTrue(scheduled['enabled'])

        # Reconstruct before timer fires.
        await self.start_events_service()

        # Simulate transient runtime delivery failure when timer fires so outbox delivery stays pending.
        reviewer_exec = service.execution(self.app['service'], 'identity:reviewer')
        self.fail_inputs_for.add(reviewer_exec)
        with patch.object(service.time, 'time', return_value=now + 120):
            await self.post('/tick', {})

        # Event published with retained instruction, cursor finished, outbox delivery pending.
        sched_events = await self.get('/events?stream=agent.schedule.reviewer')
        self.assertEqual(len(sched_events), 1)
        self.assertEqual(sched_events[0]['payload']['instruction'], instruction)
        pending = [d for d in await self.get('/deliveries') if d['status'] == 'pending']
        self.assertEqual(len(pending), 1)

        # Reconstruct again and restore runtime: pending outbox delivers ONCE, timer does not re-fire.
        await self.start_events_service()
        self.fail_inputs_for.clear()
        with patch.object(service.time, 'time', return_value=now + 180):
            await self.post('/tick', {})
        self.assertEqual(len(await self.get('/events?stream=agent.schedule.reviewer')), 1)
        self.assertEqual(len(self.requests[reviewer_exec]), 1)
        self.assertIn(instruction, next(iter(self.requests[reviewer_exec].values()))['text'])

        # Explicit disablement via cancel_schedule survives reconstruction and never fires.
        due2 = await self.post('/tools/schedule_event', {
            'id': 'disabled-check', 'at': now + 240, 'message': 'Must not fire after cancel',
        }, self.actor_headers('reviewer'))
        cancelled = await self.post('/tools/cancel_schedule', {'id': due2['id']}, self.actor_headers('reviewer'))
        self.assertFalse(cancelled['enabled'])

        await self.start_events_service()
        with patch.object(service.time, 'time', return_value=now + 360):
            await self.post('/tick', {})
        self.assertEqual(len(await self.get('/events?stream=agent.schedule.reviewer')), 1)
        stored = [s for s in await self.post('/tools/schedules', {}, self.actor_headers('reviewer')) if s['id'] == due2['id']][0]
        self.assertFalse(stored['enabled'])

    async def test_source_replacement_bumps_generation_clears_cursor_and_survives_reconstruction(self):
        await self.post('/tools/create_stream', {'id': 'reviewer.timers'}, self.actor_headers('reviewer'))
        t0 = time.time()
        with patch.object(service.time, 'time', return_value=t0):
            r1 = await self.post('/tools/configure_source', {
                'id': 'periodic.check', 'kind': 'timer', 'stream': 'reviewer.timers',
                'every_seconds': 30, 'message': 'v1 instruction',
            }, self.actor_headers('reviewer'))
            self.assertTrue(r1['enabled'])
            await self.post('/tick', {})
        with patch.object(service.time, 'time', return_value=t0 + 40):
            await self.post('/tick', {})
        ev1 = await self.get('/events?stream=reviewer.timers')
        self.assertEqual(len(ev1), 1)
        self.assertEqual(ev1[0]['payload']['instruction'], 'v1 instruction')

        # Replace source with new retained instruction -> generation increments, cursor resets.
        with patch.object(service.time, 'time', return_value=t0 + 50):
            await self.post('/tools/configure_source', {
                'id': 'periodic.check', 'kind': 'timer', 'stream': 'reviewer.timers',
                'every_seconds': 30, 'message': 'v2 replaced instruction',
            }, self.actor_headers('reviewer'))
        with contextlib.closing(dbs.connect(self.app['service']['root'])) as db:
            src = dbs.require(db, 'sources', 'periodic.check')
            self.assertEqual(src['generation'], 1)
            self.assertIsNone(dbs.get(db, 'cursors', 'periodic.check'))

        # Reconstruct service -> replaced source and generation survive.
        with patch.object(service.time, 'time', return_value=t0 + 50):
            await self.start_events_service()
            await self.post('/tick', {})
        with patch.object(service.time, 'time', return_value=t0 + 90):
            await self.post('/tick', {})
        ev2 = await self.get('/events?stream=reviewer.timers')
        self.assertEqual(len(ev2), 2)
        self.assertEqual(ev2[1]['payload']['instruction'], 'v2 replaced instruction')

        # Explicit source disablement via remove_source survives reconstruction.
        removed = await self.post('/tools/remove_source', {'id': 'periodic.check'}, self.actor_headers('reviewer'))
        self.assertFalse(removed['enabled'])
        await self.start_events_service()
        with patch.object(service.time, 'time', return_value=t0 + 200):
            await self.post('/tick', {})
        self.assertEqual(len(await self.get('/events?stream=reviewer.timers')), 2)


class TestActiveLocalInjection(unittest.IsolatedAsyncioTestCase):
    """Real cointos -> real cointos-scheduler HTTP gateway -> loopback scripted provider on local backend."""

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='generated-local-inject-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.global_tree = self.root / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)
        self.provider_requests = []

        async def upstream(request):
            body = await request.json()
            self.provider_requests.append(body)
            payload = (
                'data: ' + json.dumps({'choices': [{'delta': {'content': 'generated local response'}, 'finish_reason': None}]}) + '\n\n'
                'data: ' + json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]}) + '\n\n'
                'data: [DONE]\n\n'
            )
            return web.Response(text=payload, content_type='text/event-stream')

        provider_app = web.Application()
        provider_app.router.add_post('/v1/chat/completions', upstream)
        self.provider_runner, self.provider_url = await start_app(provider_app)
        self.addAsyncCleanup(self.provider_runner.cleanup)

        self.worker_patch = patch.object(runtime_service, 'ensure_worker')
        self.worker_patch.start()
        self.addCleanup(self.worker_patch.stop)
        self.boot_patch = patch.object(knowledge, 'bootstrap', side_effect=fake_bootstrap)
        self.boot_patch.start()
        self.addCleanup(self.boot_patch.stop)
        self.start_patch = patch.object(knowledge, 'startup', side_effect=fake_startup)
        self.start_patch.start()
        self.addCleanup(self.start_patch.stop)

        rt_config = {
            'poll_seconds': 999,
            'heartbeat_seconds': 999,
            'backends': {
                'local-fixture': {
                    'mode': 'request',
                    'location': 'local',
                    'url': self.provider_url + '/v1',
                    'model': 'local-fixture',
                    'context': 32768,
                    'output': 1024,
                    'default': True,
                }
            },
        }
        self.rt_root = self.root / 'runtime'
        self.rt_app = runtime_service.application(self.rt_root, rt_config, 'http://placeholder')
        self.rt_runner, self.rt_url = await start_app(self.rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)
        self.rt_app['service']['url'] = self.rt_url

        self.ev_app = service.application(
            self.root / 'events',
            {
                'poll_seconds': 999,
                'scheduler_url': self.rt_url,
                'scheduler_token_file': str(self.rt_root / 'token'),
                'global_tree': str(self.global_tree),
            },
            'http://placeholder',
        )
        self.ev_runner, self.ev_url = await start_app(self.ev_app)
        self.addAsyncCleanup(self.ev_runner.cleanup)
        self.ev_app['service']['url'] = self.ev_url
        self.headers = {'Authorization': 'Bearer ' + self.ev_app['service']['token']}
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

    async def post(self, path, body, headers=None, status=200):
        async with self.http.post(self.ev_url + path, json=body, headers=headers or self.headers) as resp:
            data = await resp.json()
            self.assertEqual(resp.status, status, data)
            return data

    async def test_active_local_injection_admits_inject_and_forwards_to_scripted_provider(self):
        # Create local station with explicit existing knowledge_read path.
        await self.post('/stations', {
            'id': 'local-desk', 'directory': str(self.work), 'local_only': True,
            'knowledge': False,
        })
        await self.post('/streams', {'id': 'local.signals', 'local_only': True})
        alice = await self.post('/identities', {
            'id': 'alice', 'station': 'local-desk', 'backend': 'local-fixture',
            'context': 'Generated local identity', 'publish': ['*'],
        })
        alice_exec = alice['instance']
        alice_headers = {'Authorization': 'Bearer ' + service.tool_token(self.ev_app['service'], alice_exec)}

        # send_message returns delivery: not_confirmed (user-only acknowledgements preserved).
        msg_receipt = await self.post('/tools/send_message', {
            'to': 'alice', 'text': 'Urgent local injected note',
        }, alice_headers)
        self.assertEqual(msg_receipt['delivery'], 'not_confirmed')

        await self.post('/tick', {})

        # Verify real cointos-scheduler store received an inject-mode request on the local backend.
        with contextlib.closing(runtime_store.connect(self.rt_root)) as rdb:
            reqs = [r for r in runtime_store.all_records(rdb, 'requests') if r['instance'] == alice_exec]
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]['mode'], 'inject')
        self.assertEqual(reqs[0]['state'], 'queued')

        # Exercise active local injection via worker.admit_and_inject against a loopback fake OpenCode prompt receiver
        # and verify the runtime gateway forwards the injected turn to the loopback scripted provider.
        injected_prompts = []

        async def fake_opencode_prompt(request):
            body = await request.json()
            injected_prompts.append(body)
            # Forward through the real cointos-scheduler gateway /v1/chat/completions to the loopback scripted provider.
            gw_token = runtime_service.instance_token(self.rt_app['service'], alice_exec)
            async with self.http.post(
                self.rt_url + '/v1/chat/completions',
                json={'model': 'local-fixture', 'stream': True, 'messages': [{'role': 'user', 'content': body['text']}]},
                headers={'Authorization': 'Bearer ' + gw_token},
            ) as gw_resp:
                self.assertEqual(gw_resp.status, 200)
                await gw_resp.read()
            return web.json_response({'ok': True})

        oc_app = web.Application()
        oc_app.router.add_post('/api/session/{sid}/prompt', fake_opencode_prompt)
        oc_runner, oc_url = await start_app(oc_app)
        self.addAsyncCleanup(oc_runner.cleanup)

        # Admit and inject while instance is actively running/busy.
        with runtime_store.transaction(self.rt_root) as rdb:
            inst = runtime_store.require(rdb, 'instances', alice_exec)
            inst['state'] = 'running'
            inst['session'] = 'ses-local-1'
            runtime_store.put(rdb, 'instances', alice_exec, inst)

        active_injected = []
        admitted = await asyncio.to_thread(runtime_worker.admit_and_inject, self.rt_root, alice_exec, oc_url, 'test-pass', 'ses-local-1', active_injected)
        self.assertEqual(admitted, 1)
        self.assertEqual(len(injected_prompts), 1)
        self.assertEqual(injected_prompts[0]['delivery'], 'steer')
        self.assertIn('Urgent local injected note', injected_prompts[0]['text'])
        self.assertEqual(len(self.provider_requests), 1)
        self.assertEqual(self.provider_requests[0]['model'], 'local-fixture')
        self.assertIn('Urgent local injected note', json.dumps(self.provider_requests[0]['messages']))


if __name__ == '__main__':
    unittest.main()
