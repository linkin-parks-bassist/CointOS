"""Integration tests for protected_roots, local_only isolation, and private-parent retention.

NOTE: Native OpenCode binary and Linux Landlock confinement are unavailable in this
source-only environment. Tests below exercise the real cointos HTTP/DB/service/
retention/lifecycle/grants/spawning stack against an in-process HTTP runtime fixture,
plus direct SQLite tests of cointos_scheduler.privacy.scrub_completed. They do NOT prove
native OpenCode binary or kernel Landlock enforcement (marked untested in RESULT.md).
"""
import contextlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, web
from cointos import lifecycle, retention, service, storage as dbs
from cointos_scheduler import privacy as runtime_privacy, store as runtime_store
from tests.cointos.test_events import start, seed_global_procedure


class PolicyHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='policy-integ-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.protected = self.root / 'vault' / 'personal'
        self.protected.mkdir(parents=True)
        self.global_tree = self.root / 'global' / '.knowledge'
        self.global_tree.mkdir(parents=True)
        seed_global_procedure(self.global_tree)

        self.instances = {}
        self.requests = {}
        self.runtime_events = []
        self.runtime_calls = []
        self.transcripts = {}
        self.backends = {
            'local': {'location': 'local', 'mode': 'request', 'default': True},
            'hosted': {'location': 'hosted', 'mode': 'request'},
        }

        async def runtime_handler(request):
            path = request.path.strip('/')
            body = await request.json() if request.can_read_body else {}
            self.runtime_calls.append((request.method, path, body))
            if path == 'capabilities':
                return web.json_response({
                    'execution_protocol': 2,
                    'input_modes': ['inject', 'queue'],
                    'context_versions': [1],
                    'execution_status_versions': [1],
                    'control_protocol': 1,
                    'lifecycle_push_versions': [1],
                })
            if path == 'backends':
                return web.json_response(self.backends)
            if path == 'backends/budget':
                return web.json_response({'hosted': {'allowances': [
                    {'backend_ids': ['hosted'], 'status': 'reported'},
                ]}})
            if path == 'events':
                kind = request.query.get('kind')
                after = int(request.query.get('after', '0'))
                items = [e for e in self.runtime_events if e['seq'] > after and (not kind or e['kind'] == kind)]
                return web.json_response(items)
            parts = path.split('/')
            if parts == ['instances'] and request.method == 'POST':
                ident = body['id']
                self.instances[ident] = {
                    **body,
                    'state': 'idle',
                    'exhausted': False,
                    'revision': 1,
                }
                self.requests.setdefault(ident, [])
                return web.json_response(self.instances[ident])
            if len(parts) == 2 and parts[0] == 'instances' and request.method == 'GET':
                return web.json_response(self.instances[parts[1]])
            if len(parts) == 3 and parts[0] == 'instances':
                ident, sub = parts[1], parts[2]
                if sub == 'status':
                    if ident not in self.instances:
                        return web.json_response({'error':'not found'},status=404)
                    inst = self.instances[ident]
                    return web.json_response({
                        'phase': inst['state'],
                        'revision': inst.get('revision', 1),
                        'instance': inst,
                        'requests': self.requests.get(ident, []),
                    })
                if sub == 'inputs' and request.method == 'POST':
                    req = {**body, 'state': 'queued'}
                    self.requests.setdefault(ident, []).append(req)
                    return web.json_response(req)
                if sub == 'requests':
                    return web.json_response(self.requests.get(ident, []))
                if sub == 'transcript':
                    return web.json_response(self.transcripts.get(ident, {'format': 'opencode.projected.v1', 'data': {'messages': []}}))
                if sub == 'events':
                    return web.json_response([])
                if sub == 'backend' and request.method == 'POST':
                    self.instances[ident]['backend'] = body['backend']
                    return web.json_response(self.instances[ident])
                if sub in ('stop', 'pause', 'resume', 'delete') and request.method == 'POST':
                    mapping = {'stop': 'stopped', 'pause': 'paused', 'resume': 'idle', 'delete': 'deleted'}
                    self.instances[ident]['state'] = mapping[sub]
                    return web.json_response(self.instances[ident])
                if sub == 'control' and request.method == 'POST':
                    mapping = {'stop': 'stopped', 'pause': 'paused', 'resume': 'idle', 'delete': 'deleted'}
                    self.instances[ident]['state'] = mapping.get(body['action'], self.instances[ident]['state'])
                    return web.json_response({'status': {
                        'phase': self.instances[ident]['state'],
                        'revision': self.instances[ident].get('revision', 1),
                        'instance': self.instances[ident],
                        'requests': self.requests.get(ident, []),
                    }})
                if sub == 'configuration' and request.method == 'POST':
                    self.instances[ident].update(body)
                    return web.json_response(self.instances[ident])
            return web.json_response({'error': 'not found: ' + path}, status=404)

        rt_app = web.Application()
        rt_app.router.add_route('*', '/{tail:.*}', runtime_handler)
        self.rt_runner, self.rt_url = await start(rt_app)
        self.addAsyncCleanup(self.rt_runner.cleanup)
        self.rt_token_file = self.root / 'runtime.token'
        self.rt_token_file.write_text('fixture-runtime-token\n')

        self.kt_patch = patch.dict('os.environ', {'KT_CONFIG': str(self.root / 'kt-roots.json')})
        self.kt_patch.start()
        self.addCleanup(self.kt_patch.stop)

    async def start_events(self, extra_config=None):
        config = {
            'poll_seconds': 60,
            'scheduler_url': self.rt_url,
            'scheduler_token_file': str(self.rt_token_file),
            'global_tree': str(self.global_tree),
            'runtime_push': False,
            **(extra_config or {}),
        }
        state_root = self.root / f'events-{time.monotonic_ns()}'
        app = service.application(state_root, config, 'http://placeholder')
        runner, url = await start(app)
        app['service']['url'] = url
        self.addAsyncCleanup(runner.cleanup)
        self._services = [*getattr(self, '_services', []), app['service']]
        return app['service'], url

    async def api(self, url, token, method, path, body=None):
        if path == '/tick':
            # Production prunes retention at most once a minute; each explicit tick here
            # exercises the pruning pass itself.
            for svc in getattr(self, '_services', ()):svc.pop('last_prune_at', None)
        headers = {'Authorization': 'Bearer ' + token}
        async with ClientSession() as session:
            async with session.request(method, url + path, json=body, headers=headers) as resp:
                return resp.status, await resp.json()

    def actor_token(self, svc, execution_id):
        return service.tool_token(svc, execution_id)

    def hosted_inputs(self):
        out = []
        for method, path, body in self.runtime_calls:
            if method == 'POST' and path.startswith('instances/') and path.endswith('/inputs'):
                inst_id = path.split('/')[1]
                inst = self.instances.get(inst_id, {})
                backend = self.backends.get(inst.get('backend'), {})
                if backend.get('location') == 'hosted':
                    out.append((inst_id, body))
        return out


class ProtectedRootsIntegrationTests(PolicyHarness):
    async def test_cointelpersonal_and_spawned_child_allowed_and_others_denied(self):
        svc, url = await self.start_events({
            'protected_roots': [{'path': str(self.protected), 'allowed_identity': 'cointelpersonal'}],
        })
        tok = svc['token']
        sub_protected = self.protected / 'sub'
        sub_protected.mkdir()
        symlink_protected = self.root / 'link_to_vault'
        symlink_protected.symlink_to(self.protected)
        other_dir = self.work / 'other'
        other_dir.mkdir()

        for st in (
            {'id': 'st_protected', 'directory': str(self.protected), 'tools': ['read'], 'local_only': True},
            {'id': 'st_sub', 'directory': str(sub_protected), 'tools': ['read']},
            {'id': 'st_ancestor', 'directory': str(self.protected.parent), 'tools': ['read']},
            {'id': 'st_symlink', 'directory': str(symlink_protected), 'tools': ['read']},
            {'id': 'st_read_overlap', 'directory': str(other_dir), 'read_paths': [str(self.protected.parent)], 'tools': ['read']},
            {'id': 'st_other', 'directory': str(other_dir), 'tools': ['read']},
        ):
            status, _ = await self.api(url, tok, 'POST', '/stations', st)
            self.assertEqual(status, 200)

        # Allowed root identity cointelpersonal succeeds on protected root.
        status, personal = await self.api(url, tok, 'POST', '/identities', {
            'id': 'cointelpersonal', 'station': 'st_protected', 'backend': 'local', 'context': 'personal',
        })
        self.assertEqual(status, 200)

        # Real spawned child of cointelpersonal succeeds on protected root.
        status, child = await self.api(
            url, self.actor_token(svc, personal['instance']), 'POST', '/tools/spawn_ephemeral',
            {'id': 'child-ok', 'text': 'Check fixture', 'station': 'st_protected', 'backend': 'local'},
        )
        self.assertEqual(status, 200)
        self.assertIn(child['id'], self.instances)

        # Non-allowed identities denied on exact, subpath, symlink, and explicit read_paths overlap.
        for idx, st_id in enumerate(('st_protected', 'st_sub', 'st_symlink', 'st_read_overlap')):
            status, payload = await self.api(url, tok, 'POST', '/identities', {
                'id': f'intruder_{idx}', 'station': st_id, 'backend': 'local', 'context': 'nope',
            })
            self.assertEqual(status, 400, f'{st_id} should be denied: {payload}')

        # A broad cwd above the protected root is allowed, with the protected root masked.
        status, ancestor = await self.api(url, tok, 'POST', '/identities', {
            'id': 'broad_ancestor', 'station': 'st_ancestor', 'backend': 'local', 'context': 'broad',
        })
        self.assertEqual(status, 200, ancestor)
        masked = self.instances[ancestor['instance']]['station'].get('forbidden_roots', [])
        self.assertIn(str(self.protected.resolve()), [str(Path(path).resolve()) for path in masked])

        # Non-allowed identity with spawn_stations pointing to protected station denied on spawn.
        status, other = await self.api(url, tok, 'POST', '/identities', {
            'id': 'other', 'station': 'st_other', 'backend': 'local', 'context': 'other',
            'spawn_stations': ['st_protected'],
        })
        self.assertEqual(status, 200)
        before_instances = set(self.instances)
        status, payload = await self.api(
            url, self.actor_token(svc, other['instance']), 'POST', '/tools/spawn_ephemeral',
            {'id': 'other-spawn-protected', 'text': 'Try protected', 'station': 'st_protected', 'backend': 'local'},
        )
        self.assertEqual(status, 400, f'non-allowed child spawn on protected root must be denied: {payload}')
        self.assertEqual(set(self.instances), before_instances)


class LocalOnlyIsolationIntegrationTests(PolicyHarness):
    async def _setup_basic_agents(self):
        svc, url = await self.start_events()
        tok = svc['token']
        for st in (
            {'id': 'st_local_only', 'directory': str(self.protected), 'tools': ['read'], 'local_only': True},
            {'id': 'st_public', 'directory': str(self.work), 'tools': ['read'], 'local_only': False},
        ):
            self.assertEqual((await self.api(url, tok, 'POST', '/stations', st))[0], 200)
        self.assertEqual((await self.api(url, tok, 'POST', '/streams', {'id': 'shared.notes'}))[0], 200)

        _, personal = await self.api(url, tok, 'POST', '/identities', {
            'id': 'cointelpersonal', 'station': 'st_local_only', 'backend': 'local',
            'context': 'personal', 'spawn_stations': ['st_public'],
        })
        _, alice = await self.api(url, tok, 'POST', '/identities', {
            'id': 'alice', 'station': 'st_public', 'backend': 'local',
            'context': 'alice', 'spawn_stations': ['st_local_only'],
        })
        _, cloud = await self.api(url, tok, 'POST', '/identities', {
            'id': 'cloud', 'station': 'st_public', 'backend': 'hosted',
            'context': 'cloud',
            'event_history': {'max_events': 10, 'trim_events': 1, 'include': [{'stream': 'shared.notes'}]},
        })
        return svc, url, personal, alice, cloud

    async def test_working_local_only_blocks_direct_message_emit_spawn_and_backend_change(self):
        svc, url, personal, alice, cloud = await self._setup_basic_agents()
        tok = svc['token']
        p_tok = self.actor_token(svc, personal['instance'])

        # Direct send_message to hosted identity is denied.
        status, _ = await self.api(url, p_tok, 'POST', '/tools/send_message', {'to': 'cloud', 'text': 'SECRET_DIRECT'})
        self.assertEqual(status, 400)

        # emit_event on stream subscribed by hosted identity is denied.
        self.assertEqual((await self.api(url, tok, 'POST', '/subscriptions', {
            'id': 'sub.cloud.notes', 'stream': 'shared.notes', 'target': 'cloud',
        }))[0], 200)
        status, _ = await self.api(url, p_tok, 'POST', '/tools/emit_event', {
            'stream': 'shared.notes', 'type': 'note', 'payload': {'text': 'SECRET_EMIT'},
        })
        self.assertEqual(status, 400)

        # Spawning hosted child with parent_knowledge='none' from local_only parent is denied.
        status, _ = await self.api(url, p_tok, 'POST', '/tools/spawn_ephemeral', {
            'id': 'spawn-hosted-none', 'text': 'Do work', 'backend': 'hosted',
            'station': 'st_public', 'configuration': {'parent_knowledge': 'none'},
        })
        self.assertEqual(status, 400)

        # Backend change of local_only parent to hosted is denied.
        status, _ = await self.api(url, tok, 'POST', '/identities/cointelpersonal/backend', {
            'id': 'rebind-1', 'backend': 'hosted',
        })
        self.assertEqual(status, 400)

        # Local non-local_only identity tainted by local_only delivery cannot switch to hosted or spawn hosted.
        status, _ = await self.api(url, p_tok, 'POST', '/tools/send_message', {'to': 'alice', 'text': 'TAINT_ALICE'})
        self.assertEqual(status, 200)
        self.assertEqual((await self.api(url, tok, 'POST', '/tick'))[0], 200)
        status, _ = await self.api(url, tok, 'POST', '/identities/alice/backend', {
            'id': 'rebind-alice', 'backend': 'hosted',
        })
        self.assertEqual(status, 400)
        status, _ = await self.api(url, self.actor_token(svc, alice['instance']), 'POST', '/tools/spawn_ephemeral', {
            'id': 'alice-hosted-none', 'text': 'Leak', 'backend': 'hosted',
            'configuration': {'parent_knowledge': 'none'},
        })
        self.assertEqual(status, 400)
        self.assertEqual(self.hosted_inputs(), [])

    async def test_defect_d1_local_only_send_message_to_hosted_ephemeral_child(self):
        svc, url, personal, alice, _ = await self._setup_basic_agents()
        tok = svc['token']
        status, _ = await self.api(
            url, self.actor_token(svc, alice['instance']), 'POST', '/tools/list_backends',
            {'budget': True, 'station': 'st_public'},
        )
        self.assertEqual(status, 200)
        status, job_hosted = await self.api(
            url, self.actor_token(svc, alice['instance']), 'POST', '/tools/spawn_ephemeral',
            {'id': 'alice-hosted-job', 'text': 'Run on cloud', 'backend': 'hosted', 'station': 'st_public',
             'model_choice': 'The fixture needs hosted inference and its allowance is reported.'},
        )
        self.assertEqual(status, 200)
        self.runtime_calls.clear()

        status, _ = await self.api(
            url, self.actor_token(svc, personal['instance']), 'POST', '/tools/send_message',
            {'to': job_hosted['id'], 'text': 'LOCAL_ONLY_SECRET_D1'},
        )
        if status == 200:
            await self.api(url, tok, 'POST', '/tick')
        leaked = [body for _, body in self.hosted_inputs() if 'LOCAL_ONLY_SECRET_D1' in json.dumps(body)]
        self.assertEqual(leaked, [], 'local_only message leaked to hosted ephemeral child')

    async def test_defect_d2_event_history_leaks_local_only_event_to_hosted_backend(self):
        svc, url, personal, alice, _ = await self._setup_basic_agents()
        tok = svc['token']

        # No subscription on shared.notes, so local_only emit_event succeeds.
        status, _ = await self.api(
            url, self.actor_token(svc, personal['instance']), 'POST', '/tools/emit_event',
            {'stream': 'shared.notes', 'type': 'note', 'payload': {'text': 'LOCAL_ONLY_SECRET_D2'}},
        )
        self.assertEqual(status, 200)
        self.runtime_calls.clear()

        # Ordinary non-local-only message wakes hosted cloud; its event_history pulls shared.notes.
        status, _ = await self.api(
            url, self.actor_token(svc, alice['instance']), 'POST', '/tools/send_message',
            {'to': 'cloud', 'text': 'Ordinary wake'},
        )
        self.assertEqual(status, 200)
        await self.api(url, tok, 'POST', '/tick')
        leaked = [body for _, body in self.hosted_inputs() if 'LOCAL_ONLY_SECRET_D2' in json.dumps(body)]
        self.assertEqual(leaked, [], 'local_only event leaked via hosted identity event_history')

    async def test_defect_d3_local_only_station_ephemeral_can_message_hosted(self):
        svc, url, _, alice, _ = await self._setup_basic_agents()
        tok = svc['token']
        status, secret_job = await self.api(
            url, self.actor_token(svc, alice['instance']), 'POST', '/tools/spawn_ephemeral',
            {'id': 'alice-local-secret-job', 'text': 'Inspect secret station', 'backend': 'local', 'station': 'st_local_only'},
        )
        self.assertEqual(status, 200)
        self.runtime_calls.clear()

        status, _ = await self.api(
            url, self.actor_token(svc, secret_job['id']), 'POST', '/tools/send_message',
            {'to': 'cloud', 'text': 'LOCAL_ONLY_SECRET_D3'},
        )
        if status == 200:
            await self.api(url, tok, 'POST', '/tick')
        leaked = [body for _, body in self.hosted_inputs() if 'LOCAL_ONLY_SECRET_D3' in json.dumps(body)]
        self.assertEqual(leaked, [], 'local_only station ephemeral leaked message to hosted identity')

    async def test_defect_d4_disabled_subscription_allows_send_message_and_inbox_to_hosted(self):
        svc, url, personal, _, cloud = await self._setup_basic_agents()
        tok = svc['token']
        status, _ = await self.api(url, tok, 'PATCH', '/subscriptions/messages.cloud', {'enabled': False})
        self.assertEqual(status, 200)

        status, _ = await self.api(
            url, self.actor_token(svc, personal['instance']), 'POST', '/tools/send_message',
            {'to': 'cloud', 'text': 'LOCAL_ONLY_SECRET_D4'},
        )
        if status == 200:
            _, messages = await self.api(url, self.actor_token(svc, cloud['instance']), 'POST', '/tools/inbox', {})
            leaked = [m for m in messages if 'LOCAL_ONLY_SECRET_D4' in json.dumps(m)]
            self.assertEqual(leaked, [], 'hosted identity read local_only message via inbox')


class PrivacyLifecycleIntegrationTests(PolicyHarness):
    async def _setup_private_parent(self):
        svc, url = await self.start_events()
        tok = svc['token']
        self.assertEqual((await self.api(url, tok, 'POST', '/stations', {
            'id': 'st_personal', 'directory': str(self.protected), 'tools': ['read'], 'local_only': True,
        }))[0], 200)
        self.assertEqual((await self.api(url, tok, 'POST', '/streams', {'id': 'personal.in', 'local_only': True}))[0], 200)
        status, personal = await self.api(url, tok, 'POST', '/identities', {
            'id': 'cointelpersonal',
            'station': 'st_personal',
            'backend': 'local',
            'context': 'Personal persistent parent',
            'privacy': {'diagnostics': False, 'completed_turns': 'discard'},
            'event_history': {'max_events': 3, 'trim_events': 1, 'include': [{'stream': 'personal.in'}]},
        })
        self.assertEqual(status, 200)
        self.assertEqual((await self.api(url, tok, 'POST', '/subscriptions', {
            'id': 'sub.personal', 'stream': 'personal.in', 'target': 'cointelpersonal',
        }))[0], 200)
        return svc, url, personal

    async def test_private_parent_retention_obligations_native_predecessor_and_child_default_storage(self):
        svc, url, personal = await self._setup_private_parent()
        tok = svc['token']

        # Seed one unfinished obligation and one finished obligation.
        with dbs.transaction(svc['root']) as db:
            dbs.put(db, 'obligations', 'obligation.cointelpersonal.open', {
                'id': 'obligation.cointelpersonal.open', 'identity': 'cointelpersonal',
                'state': 'open', 'instruction': 'KEEP_UNFINISHED_OBLIGATION',
            })
            dbs.put(db, 'obligations', 'obligation.cointelpersonal.done', {
                'id': 'obligation.cointelpersonal.done', 'identity': 'cointelpersonal',
                'state': 'finished', 'instruction': 'SCRUB_FINISHED_OBLIGATION',
            })

        # Deliver 3 events (max_events=3, trim_events=1 -> evt1 rolls out at evt3 (Coin boundary)).
        evts = []
        seq = 1
        for i in range(1, 4):
            status, evt = await self.api(url, tok, 'POST', '/events', {
                'id': f'p-evt-{i}', 'stream': 'personal.in', 'type': 'note', 'payload': {'text': f'PERSONAL_TURN_{i}'},
            })
            self.assertEqual(status, 200)
            evts.append(evt)
            self.assertEqual((await self.api(url, tok, 'POST', '/tick'))[0], 200)
            with contextlib.closing(dbs.connect(svc['root'])) as db:
                row = db.execute('SELECT id, request FROM deliveries WHERE event=?', (evt['id'],)).fetchone()
            req_id = json.loads(row['request'])['id']
            lifecycle.consume(svc, {
                'seq': seq, 'owner': personal['instance'], 'kind': 'request.complete',
                'data': {'id': req_id}, 'at': time.time(),
            }, service.publish_tx)
            seq += 1

        self.assertEqual((await self.api(url, tok, 'POST', '/tick'))[0], 200)

        with contextlib.closing(dbs.connect(svc['root'])) as db:
            e1 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (evts[0]['id'],)).fetchone())
            e2 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (evts[1]['id'],)).fetchone())
            e3 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (evts[2]['id'],)).fetchone())
            deliveries = [dict(r) for r in db.execute('SELECT * FROM deliveries')]
            ob_open = dbs.require(db, 'obligations', 'obligation.cointelpersonal.open')
            ob_done = dbs.require(db, 'obligations', 'obligation.cointelpersonal.done')

        self.assertEqual(e1['payload'], retention.TOMBSTONE)
        self.assertEqual(e2['payload'], {'text': 'PERSONAL_TURN_2'})
        self.assertEqual(e3['payload'], {'text': 'PERSONAL_TURN_3'})
        self.assertTrue(all(d['request'] is None for d in deliveries))
        self.assertEqual(ob_open.get('instruction'), 'KEEP_UNFINISHED_OBLIGATION')
        self.assertNotIn('instruction', ob_done)

        events_dir = svc['root'] / 'identities' / 'cointelpersonal' / 'events'
        self.assertFalse((events_dir / f"{evts[0]['id']}.json").exists())
        self.assertTrue((events_dir / f"{evts[1]['id']}.json").exists())
        self.assertTrue((events_dir / f"{evts[2]['id']}.json").exists())

        # Child job retains ordinary default storage intentionally (no privacy restriction passed).
        status, child = await self.api(
            url, self.actor_token(svc, personal['instance']), 'POST', '/tools/spawn_ephemeral',
            {'id': 'personal-child', 'text': 'Ordinary child job', 'backend': 'local'},
        )
        self.assertEqual(status, 200)
        self.assertNotIn('privacy', self.instances[child['id']])
        self.assertTrue((svc['root'] / 'ephemera' / child['id'] / 'events').is_dir())

        # Exhaust personal persistent parent -> canonical native reference, no extra transcript file copy.
        old_exec = personal['instance']
        self.instances[old_exec]['state'] = 'exhausted'
        self.instances[old_exec]['exhausted'] = True
        self.transcripts[old_exec] = {'format': 'opencode.projected.v1', 'data': {'messages': [{'role': 'user', 'text': 'CANONICAL_NATIVE'}]}}
        self.runtime_events.append({
            'seq': 100, 'owner': old_exec, 'kind': 'context.exhausted',
            'data': {'transcript_available': True}, 'at': time.time(),
        })
        self.assertEqual((await self.api(url, tok, 'POST', '/tick'))[0], 200)

        prev_dir = svc['root'] / 'identities' / 'cointelpersonal' / 'previous'
        self.assertFalse((prev_dir / f'{old_exec}.json').exists())
        with contextlib.closing(dbs.connect(svc['root'])) as db:
            prev_rec = dbs.require(db, 'previous_transcripts', old_exec)
            updated_personal = dbs.require(db, 'identities', 'cointelpersonal')
        self.assertTrue(prev_rec['native'])
        self.assertIsNone(prev_rec['path'])
        self.assertNotEqual(updated_personal['instance'], old_exec)
        self.assertEqual(self.instances[updated_personal['instance']].get('privacy'), {
            'diagnostics': False, 'completed_turns': 'discard',
        })

        # Replacement parent reads canonical exhausted predecessor via native runtime endpoint.
        status, transcript = await self.api(
            url, self.actor_token(svc, updated_personal['instance']), 'POST', '/tools/read_previous_transcript', {'format': 'raw', 'index': 0},
        )
        self.assertEqual(status, 200)
        self.assertEqual(transcript['transcript'][0]['text'], 'CANONICAL_NATIVE')

    async def test_defect_d5_second_idle_identity_blocks_all_event_tombstoning(self):
        svc, url, personal = await self._setup_private_parent()
        tok = svc['token']
        self.assertEqual((await self.api(url, tok, 'POST', '/stations', {
            'id': 'st_helper', 'directory': str(self.work), 'tools': ['read'],
        }))[0], 200)
        self.assertEqual((await self.api(url, tok, 'POST', '/identities', {
            'id': 'helper', 'station': 'st_helper', 'backend': 'local', 'context': 'idle helper',
        }))[0], 200)

        evts = []
        for i in range(1, 4):
            _, evt = await self.api(url, tok, 'POST', '/events', {
                'id': f'd5-evt-{i}', 'stream': 'personal.in', 'type': 'note', 'payload': {'text': f'D5_SECRET_{i}'},
            })
            evts.append(evt)
            await self.api(url, tok, 'POST', '/tick')
            with contextlib.closing(dbs.connect(svc['root'])) as db:
                row = db.execute('SELECT request FROM deliveries WHERE event=?', (evt['id'],)).fetchone()
            req_id = json.loads(row['request'])['id']
            lifecycle.consume(svc, {
                'seq': i, 'owner': personal['instance'], 'kind': 'request.complete',
                'data': {'id': req_id}, 'at': time.time(),
            }, service.publish_tx)

        await self.api(url, tok, 'POST', '/tick')
        with contextlib.closing(dbs.connect(svc['root'])) as db:
            e1 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (evts[0]['id'],)).fetchone())
        self.assertEqual(e1['payload'], retention.TOMBSTONE, 'second idle identity prevented tombstoning old private event')

    async def test_defect_d6_poll_mode_never_scrubs_completed_requests_or_old_projections(self):
        svc, url, personal = await self._setup_private_parent()
        tok = svc['token']
        evts = []
        for i in range(1, 4):
            _, evt = await self.api(url, tok, 'POST', '/events', {
                'id': f'd6-evt-{i}', 'stream': 'personal.in', 'type': 'note', 'payload': {'text': f'D6_SECRET_{i}'},
            })
            evts.append(evt)
            await self.api(url, tok, 'POST', '/tick')
            with contextlib.closing(dbs.connect(svc['root'])) as db:
                row = db.execute('SELECT request FROM deliveries WHERE event=?', (evt['id'],)).fetchone()
            req_id = json.loads(row['request'])['id']
            # Runtime records request.complete, observed only via poll() when runtime_push=False.
            self.runtime_events.append({
                'seq': i, 'owner': personal['instance'], 'kind': 'request.complete',
                'data': {'id': req_id}, 'at': time.time(),
            })

        await self.api(url, tok, 'POST', '/tick')
        with contextlib.closing(dbs.connect(svc['root'])) as db:
            deliveries = [dict(r) for r in db.execute('SELECT * FROM deliveries')]
        self.assertTrue(all(d['request'] is None for d in deliveries), 'poll mode never scrubbed completed delivery request duplicates')

    async def test_defect_d7_respawn_record_retains_input_duplicate_after_completion(self):
        svc, url, personal = await self._setup_private_parent()
        tok = svc['token']
        _, evt = await self.api(url, tok, 'POST', '/events', {
            'id': 'd7-evt-1', 'stream': 'personal.in', 'type': 'note', 'payload': {'text': 'D7_SENSITIVE_HISTORY'},
        })
        await self.api(url, tok, 'POST', '/tick')
        old_exec = personal['instance']
        self.instances[old_exec]['state'] = 'exhausted'
        self.instances[old_exec]['exhausted'] = True
        self.runtime_events.append({
            'seq': 10, 'owner': old_exec, 'kind': 'context.exhausted',
            'data': {'transcript_available': True}, 'at': time.time(),
        })
        await self.api(url, tok, 'POST', '/tick')

        with contextlib.closing(dbs.connect(svc['root'])) as db:
            respawns = dbs.objects(db, 'respawns')
            updated = dbs.require(db, 'identities', 'cointelpersonal')
        self.assertEqual(len(respawns), 1)
        respawn_req_id = respawns[0]['input']['id']
        lifecycle.consume(svc, {
            'seq': 11, 'owner': updated['instance'], 'kind': 'request.complete',
            'data': {'id': respawn_req_id}, 'at': time.time(),
        }, service.publish_tx)
        await self.api(url, tok, 'POST', '/tick')

        with contextlib.closing(dbs.connect(svc['root'])) as db:
            respawns_after = dbs.objects(db, 'respawns')
        self.assertNotIn('D7_SENSITIVE_HISTORY', json.dumps(respawns_after), 'respawns record retained input duplicate')

    def test_defect_d8_runtime_scrub_completed_leaves_raw_bytes_in_sqlite(self):
        rt_root = runtime_store.initialize(self.root / 'rt-scrub-db')
        with runtime_store.transaction(rt_root) as db:
            runtime_store.put(db, 'instances', 'priv1', {
                'id': 'priv1', 'privacy': {'diagnostics': False, 'completed_turns': 'discard'},
            })
            runtime_store.put(db, 'requests', 'req1', {
                'id': 'req1', 'instance': 'priv1', 'state': 'complete',
                'text': 'RUNTIME_PRIVATE_SECRET_D8_PAYLOAD',
                'context': {'history': [{'role': 'user', 'content': 'RUNTIME_PRIVATE_SECRET_D8_HISTORY'}]},
            })
        runtime_privacy.scrub_completed(rt_root, 'priv1')
        raw = b''.join(
            p.read_bytes()
            for p in (rt_root / 'runtime.db', rt_root / 'runtime.db-wal')
            if p.exists()
        )
        self.assertNotIn(b'RUNTIME_PRIVATE_SECRET_D8', raw, 'scrubbed private bytes remain in runtime.db/WAL')


if __name__ == '__main__':
    unittest.main()
