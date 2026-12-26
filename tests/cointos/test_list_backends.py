import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest
from aiohttp import ClientSession, web

from cointos import context as event_context, knowledge, mcp, service, spawning, storage as dbs, backend_access


GENERATED_BACKENDS = {
    'hosted-primary': {
        'mode': 'request',
        'location': 'hosted',
        'model': 'generated-hosted-v1',
        'context': 131072,
        'output': 16384,
        'url': 'https://provider.invalid/v1',
        'api_key_env': 'HOSTED_SECRET_ENV',
        'api_key': 'sk-generated-secret',
        'headers': {'Authorization': 'Bearer generated-header-secret'},
        'body_defaults': {'tenant': 'internal-fixture'},
        'session_header': 'x-session-id',
        'message_prefix_field': 'cache_prefix_messages',
        'timeout': 60,
    },
    'local-step': {
        'mode': 'step',
        'location': 'local',
        'model': 'generated-local-step',
        'context': 65536,
        'output': 8192,
        'default': True,
        'url': 'http://127.0.0.1:8731',
        'adapter': 'cointos_scheduler.control_socket',
        'cache_directory': '/var/tmp/generated-cache',
        'namespace': 'generated-ns',
        'pool': 'local-gpu',
        'weights_bytes': 1024,
        'reserve_bytes': 256,
    },
    'local-minimal': {
        'mode': 'request',
        'location': 'local',
        'model': 'generated-local-min',
        'url': 'http://127.0.0.1:13305/v1',
    },
}

FORBIDDEN_FIELDS = {
    'url', 'api_key', 'api_key_env', 'headers', 'adapter', 'cache_directory',
    'namespace', 'pool', 'body_defaults', 'session_header', 'message_prefix_field',
    'timeout', 'weights_bytes', 'reserve_bytes',
}


async def start(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    return runner, 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])


class ListBackendsUnit(unittest.TestCase):
    def test_public_backends_sanitizes_and_filters(self):
        all_visible = spawning.public_backends(GENERATED_BACKENDS, local_only=False)
        self.assertEqual([item['id'] for item in all_visible], ['hosted-primary', 'local-minimal', 'local-step'])
        for item in all_visible:
            self.assertFalse(FORBIDDEN_FIELDS & set(item))
        self.assertEqual(all_visible[0], {
            'id': 'hosted-primary', 'location': 'hosted', 'model': 'generated-hosted-v1',
            'mode': 'request', 'context': 131072, 'output': 16384,
        })
        self.assertEqual(all_visible[1], {
            'id': 'local-minimal', 'location': 'local', 'model': 'generated-local-min', 'mode': 'request',
        })
        self.assertEqual(all_visible[2], {
            'id': 'local-step', 'location': 'local', 'model': 'generated-local-step',
            'mode': 'step', 'context': 65536, 'output': 8192, 'default': True,
        })

        local_visible = spawning.public_backends(GENERATED_BACKENDS, local_only=True)
        self.assertEqual([item['id'] for item in local_visible], ['local-minimal', 'local-step'])
        self.assertTrue(all(item['location'] == 'local' for item in local_visible))

    def test_mcp_schema_and_dispatch(self):
        schema = next((item for item in mcp.TOOLS if item['name'] == 'list_backends'), None)
        self.assertIsNotNone(schema)
        self.assertEqual(schema['inputSchema'], {
            'type': 'object', 'required': [], 'additionalProperties': False,
            'properties': {'station': {'type': 'string'}, 'compaction': {'type': 'boolean'},
                           'provider': {'type': 'string'}, 'budget': {'type': 'boolean'}, 'detail': {'type': 'boolean'}},
        })
        expected = spawning.public_backends(GENERATED_BACKENDS, local_only=True)
        with patch.dict(os.environ, {'COINTOS_URL': 'http://fixture', 'COINTOS_TOKEN': 'tok', 'COINTOS_TIMEOUT': '120'}), \
             patch.object(mcp, 'call', return_value=expected) as mocked:
            response = mcp.respond({'method': 'tools/call', 'params': {'name': 'list_backends', 'arguments': {}}})
        # Non-waiting tool calls are bounded by COINTOS_TIMEOUT; only waits are unbounded.
        mocked.assert_called_once_with('http://fixture', 'tok', 'tools/list_backends', {}, timeout=120.0)
        self.assertFalse(response.get('isError', False))
        self.assertEqual(json.loads(response['content'][0]['text']), expected)


class ListBackendsService(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work_open = self.root / 'open'
        self.work_local = self.root / 'local'
        self.work_open.mkdir()
        self.work_local.mkdir()
        global_tree = self.root / 'global' / '.knowledge'
        global_tree.mkdir(parents=True)
        self.instances = {}
        self.requests = {}
        self.runtime_calls = []
        self.runtime_telemetry = {'memory': {'models': []}, 'generation': {}, 'instances': {}}
        # Mirror cointos-scheduler GET /backends (which strips only *key* fields, leaving url/headers/etc.).
        self.runtime_backends = {
            name: {k: v for k, v in value.items() if 'key' not in k}
            for name, value in GENERATED_BACKENDS.items()
        }

        async def runtime(request):
            path = request.path.strip('/').split('/')
            body = await request.json() if request.can_read_body else None
            self.runtime_calls.append((request.method, path, body))
            if path == ['backends']:
                return web.json_response(self.runtime_backends)
            if path == ['telemetry']:
                return web.json_response(self.runtime_telemetry)
            if path == ['backends', 'budget']:
                return web.json_response({'local': {'allowances': [{'backend_ids': body['backend_ids'],
                                                                    'status': 'local'}]}})
            if path == ['capabilities']:
                return web.json_response({
                    'context_versions': [1], 'execution_protocol': 2, 'input_modes': ['inject', 'queue'],
                    'execution_status_versions': [1], 'control_protocol': 1,
                })
            if path == ['instances']:
                self.instances[body['id']] = body
                return web.json_response(body)
            if len(path) == 2 and path[0] == 'instances':
                return web.json_response(self.instances[path[1]])
            if len(path) == 3 and path[2] == 'status':
                if path[1] not in self.instances:
                    return web.json_response({'error': 'not found'}, status=404)
                instance = self.instances[path[1]]
                return web.json_response({
                    'instance': instance, 'requests': list(self.requests.get(path[1], {}).values()),
                    'revision': len(self.runtime_calls), 'phase': 'idle',
                })
            if len(path) == 3 and path[2] in ('requests', 'inputs'):
                if body is None:
                    return web.json_response(list(self.requests.get(path[1], {}).values()))
                records = self.requests.setdefault(path[1], {})
                records.setdefault(body['id'], {**body, 'state': 'queued'})
                return web.json_response(records[body['id']])
            return web.json_response({'ok': True})

        runtime_app = web.Application()
        runtime_app.router.add_route('*', '/{tail:.*}', runtime)
        self.runtime_runner, scheduler_url = await start(runtime_app)
        self.addAsyncCleanup(self.runtime_runner.cleanup)
        token_path = self.root / 'runtime-token'
        token_path.write_text('runtime-fixture')
        self.app = service.application(
            self.root / 'state',
            {'scheduler_url': scheduler_url, 'scheduler_token_file': str(token_path), 'global_tree': str(global_tree), 'poll_seconds': 999},
            'http://placeholder',
        )
        self.runner, self.url = await start(self.app)
        self.app['service']['url'] = self.url
        self.app['service']['task'].cancel()
        await asyncio.gather(self.app['service']['task'], return_exceptions=True)
        self.addAsyncCleanup(self.runner.cleanup)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.headers = {'Authorization': 'Bearer ' + self.app['service']['token']}

        def fake_private(directory):
            path = Path(directory) / '.knowledge'
            path.mkdir(parents=True, exist_ok=True)
            return path

        self.patch_init = patch.object(service, 'init_knowledge', side_effect=fake_private)
        self.patch_bootstrap = patch.object(knowledge, 'bootstrap', side_effect=lambda directory, persona, global_tree=None: fake_private(directory))
        self.patch_startup = patch.object(knowledge, 'startup', return_value='fixture startup')
        self.patch_init.start()
        self.patch_bootstrap.start()
        self.patch_startup.start()
        self.addCleanup(self.patch_init.stop)
        self.addCleanup(self.patch_bootstrap.stop)
        self.addCleanup(self.patch_startup.stop)

        await self.post('/stations', {'id': 'open-desk', 'directory': str(self.work_open), 'tools': ['read']})
        await self.post('/stations', {'id': 'local-desk', 'directory': str(self.work_local), 'local_only': True, 'tools': ['read']})
        await self.post('/identities', {
            'id': 'open-agent', 'station': 'open-desk', 'backend': 'local-step',
            'spawn_stations': ['local-desk'], 'context': 'open fixture',
        })
        await self.post('/identities', {
            'id': 'local-agent', 'station': 'local-desk', 'backend': 'local-step',
            'spawn_stations': ['open-desk'], 'context': 'local fixture',
        })
        await self.post('/identities', {
            'id': 'restricted-agent', 'station': 'open-desk', 'backend': 'local-step',
            'agent_tools': ['list_streams'], 'context': 'restricted fixture',
        })

    async def post(self, path, body, headers=None, status=200):
        async with self.http.post(self.url + path, json=body, headers=headers or self.headers) as response:
            result = await response.json()
            self.assertEqual(response.status, status, result)
            return result

    def actor_headers(self, identity_id):
        with dbs.connect(self.app['service']['root']) as db:
            identity = dbs.require(db, 'identities', identity_id)
        return {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], identity['instance'])}

    def child_headers(self, job):
        return {'Authorization': 'Bearer ' + service.tool_token(self.app['service'], job['id'])}

    @pytest.mark.slow
    async def test_self_wake_admin_to_scheduler_queue(self):
        state = self.app['service']
        path = '/identities/open-agent/self-wake'
        async with self.http.get(self.url + path, headers=self.headers) as response:
            self.assertFalse((await response.json())['self_wake'])
        await self.post(path, {'self_wake': 1}, status=400)
        for invalid in (-1, 1441, True, 1.5, '8'):
            await self.post(path, {'self_wake': True, 'self_wake_per_day': invalid}, status=400)
        result = await self.post(path, {'self_wake': True, 'self_wake_per_day': 16})
        self.assertTrue(result['self_wake'])
        self.assertEqual(result['self_wake_per_day'], 16)
        self.runtime_telemetry = {'generation': {'queued': 0, 'running': 0}}
        state.pop('_self_wake_sample', None)
        with patch('cointos.self_wake.random.Random') as rng, \
                patch('cointos.self_wake.os.getloadavg', return_value=(0, 0, 0)), \
                patch('cointos.self_wake.telemetry.host', return_value={'gpu_busy_percent': 0}):
            rng.return_value.random.return_value = 0
            await service.self_wake.poll(state, service.publish_tx, service._notify_event)
        # Simulate a committed scheduler admission whose response was lost.
        api = service.runtime
        async def lose_ack(state, path, body=None):
            result = await api(state, path, body)
            if path.endswith('/inputs'):
                raise TimeoutError('lost response')
            return result

        with patch.object(service, 'runtime', lose_ack):
            await service._drain_deliveries(state, False)
        with dbs.transaction(state['root']) as db:
            identity = dbs.require(db, 'identities', 'open-agent')
            self.assertEqual(db.execute("SELECT status FROM deliveries WHERE subscription='self-wake.open-agent'").fetchone()[0], 'pending')
        await service._drain_deliveries(state, False)
        self.assertEqual(len([p for _, p, _ in self.runtime_calls if p[-1] == 'inputs']), 1)
        with dbs.transaction(state['root']) as db:
            self.assertTrue(identity['definition']['self_wake'])
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT target,status FROM deliveries WHERE subscription='self-wake.open-agent'")],
                [('open-agent', 'accepted')])
        requests = list(self.requests[identity['instance']].values())
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['mode'], 'queue')
        for phrase in ('self.wake', 'Notify the user only', 'multi-hour local jobs only overnight',
                       'Prefer local ephemera overnight', 'day prefer hosted backends'):
            self.assertIn(phrase, requests[0]['text'])
        async with self.http.get(self.url + path, headers=self.headers) as response:
            self.assertEqual((await response.json())['self_wake_used_24h'], 1)
        self.assertFalse((await self.post(path, {'self_wake': False}))['self_wake'])

    async def test_timer_receipt_sync_and_restart_cannot_change_agent_policy(self):
        state = self.app['service']
        with dbs.transaction(state['root']) as db:
            backend_access.set_policy(db, 'open-agent', ['local', 'hosted-primary'])
            dbs.put(db, 'streams', 'stale-schedule', {'id': 'stale-schedule', 'allowed_providers': ['local']})
            dbs.put(db, 'subscriptions', 'stale-schedule', {'id': 'stale-schedule', 'stream': 'stale-schedule', 'target': 'open-agent'})
            dbs.put(db, 'streams', 'stale-receipts', {'id': 'stale-receipts', 'allowed_providers': ['local']})
            dbs.put(db, 'subscriptions', 'stale-receipts', {'id': 'stale-receipts', 'stream': 'stale-receipts', 'target': 'open-agent'})
        headers = self.actor_headers('open-agent')
        expected = ['hosted-primary', 'local-minimal', 'local-step']
        for cycle in range(3):
            with dbs.transaction(state['root']) as db:
                timer = service.publish_tx(db, 'stale-schedule', 'timer.due', {}, 'system', 'timer-' + str(cycle))
                receipt = service.publish_tx(db, 'stale-receipts', 'telegram.message.delivered', {}, 'open-agent', 'receipt-' + str(cycle))
                stale = dbs.require(db, 'identities', 'open-agent')
                stale.update(allowed_providers=['local'], disclosure_local_only=True)
                dbs.put(db, 'identities', 'open-agent', stale)
                station = dbs.require(db, 'stations', 'open-desk')
                dbs.put(db, 'stations', 'open-desk', {**station, 'allowed_providers': ['local']})
            await self.post('/tick', {})
            await service.sync_runtime_metadata(state)
            backend_access.migrate(state['root'])
            rows = await self.post('/tools/list_backends', {}, headers)
            self.assertEqual([row['id'] for row in rows], expected)
            with dbs.connect(state['root']) as db:
                self.assertNotIn('allowed_providers', dbs.require(db, 'identities', 'open-agent'))
                for event in (timer, receipt):
                    self.assertEqual(db.execute('SELECT status FROM deliveries WHERE event=?', (event['id'],)).fetchone()[0], 'accepted')
        async with self.http.put(self.url + '/identities/open-agent/backend-policy', json={'providers': ['local']}, headers=headers) as response:
            self.assertEqual(response.status, 401)
        async with self.http.put(self.url + '/identities/open-agent/backend-policy', json={'providers': ['local']}, headers=self.headers) as response:
            self.assertEqual(response.status, 200)
        rows = await self.post('/tools/list_backends', {}, headers)
        self.assertEqual([row['id'] for row in rows], ['local-minimal', 'local-step'])

    async def test_admin_can_update_existing_station_without_recreating_identity(self):
        original = await self.post('/stations', {'id': 'open-desk', 'directory': str(self.work_open), 'tools': ['*']})
        self.assertEqual(original['tools'], ['*'])
        with dbs.connect(self.app['service']['root']) as db:
            station = dbs.require(db, 'stations', 'open-desk')
            identity = dbs.require(db, 'identities', 'open-agent')
        self.assertEqual(station['tools'], ['*'])
        self.assertEqual(identity['station'], 'open-desk')

    async def test_subscription_listing_is_an_array_scoped_to_the_caller(self):
        with dbs.transaction(self.app['service']['root']) as db:
            parent = dbs.require(db,'identities','open-agent')
            dbs.put(db,'subscriptions','mine',{'id':'mine','stream':'generated','target':'open-agent','enabled':True})
            dbs.put(db,'subscriptions','automatic',{'id':'automatic','stream':'generated','target':'open-agent','execution':parent['instance'],'enabled':True})
            dbs.put(db,'subscriptions','other',{'id':'other','stream':'private','target':'local-agent'})
            dbs.put(db,'subscriptions','child',{'id':'child','stream':'private','target':'open-agent','execution':'child-run'})
        rows=await self.post('/tools/list_subscriptions',{},self.actor_headers('open-agent'))
        self.assertIsInstance(rows,list)
        ids={row['id'] for row in rows}
        self.assertIn('mine',ids)
        self.assertIn('automatic',ids)
        self.assertNotIn('other',ids)
        self.assertNotIn('child',ids)

    async def test_resident_large_local_model_suppresses_competing_local_catalog(self):
        headers = self.actor_headers('open-agent')
        self.runtime_telemetry = {
            'memory': {
                'models': [
                    {'id': 'generated-local-step', 'weights_bytes': 8 * 1024 ** 3, 'source': 'native'},
                    # Configuration-only catalog entries do not count as resident models.
                    {'id': 'generated-local-min', 'weights_bytes': None, 'source': 'configured'},
                ],
                'headroom_bytes': 1024 ** 3,
            },
            'generation': {}, 'instances': {},
        }
        result = await self.post('/tools/list_backends', {}, headers)
        self.assertEqual([item['id'] for item in result], ['hosted-primary', 'local-step'])

        # With no large resident model both local backends remain advertised.
        self.runtime_telemetry = {'memory': {'models': []}, 'generation': {}, 'instances': {}}
        result = await self.post('/tools/list_backends', {}, headers)
        self.assertEqual(
            [item['id'] for item in result],
            ['hosted-primary', 'local-minimal', 'local-step'],
        )

        # Unknown resident model still leaves one local choice (the caller's default).
        self.runtime_telemetry = {
            'memory': {'models': [{'id': 'qfn', 'weights_bytes': 8 * 1024 ** 3}]},
            'generation': {}, 'instances': {},
        }
        result = await self.post('/tools/list_backends', {}, headers)
        self.assertEqual([item['id'] for item in result], ['hosted-primary', 'local-step'])

    async def test_budget_queries_only_models_visible_at_target_station(self):
        headers = self.actor_headers('open-agent')
        with dbs.transaction(self.app['service']['root']) as db:
            backend_access.set_policy(db, 'open-agent', ['local'])
        result = await self.post('/tools/list_backends', {'station': 'local-desk', 'budget': True}, headers)
        self.assertEqual(result['station'], 'local-desk')
        ids = ['local-minimal', 'local-step']
        self.assertEqual([item['id'] for item in result['backends']], ids)
        self.assertNotIn('providers',result)
        self.assertTrue(all('usage' not in row for row in result['backends']))
        result = await self.post('/tools/list_backends', {'station':'local-desk','budget':True,'detail':True},headers)
        self.assertEqual(result['providers']['local']['allowances'][0]['backend_ids'], ids)
        self.assertEqual(result['usage'], [{'provider': 'local', 'status': 'local'}])
        self.assertTrue(all(row['usage'] == [{'status': 'local'}] for row in result['backends']))
        await self.post('/tools/list_backends', {'station': 'not-granted', 'budget': True}, headers, status=400)
        result = await self.post('/tools/list_backends', {'provider': 'local', 'compaction': False}, headers)
        self.assertEqual([item['id'] for item in result], ids)

    async def test_usage_only_returns_station_scoped_meter_without_prices(self):
        headers = self.actor_headers('open-agent')
        result = await self.post('/tools/get_provider_usage', {'provider': 'local'}, headers)
        self.assertEqual(result, {'usage': [{'provider': 'local', 'status': 'local'}], 'station': 'open-desk'})
        call = next(body for _, path, body in reversed(self.runtime_calls) if path == ['backends', 'budget'])
        self.assertEqual(call, {'backend_ids': ['local-minimal', 'local-step'], 'include_prices': False})
        await self.post('/tools/get_provider_usage', {'station': 'not-granted'}, headers, status=400)

    async def test_visibility_sanitization_local_only_and_ceilings(self):
        # 1. Unrestricted persistent identity sees all sanitized backends, no URL/headers/secrets.
        open_headers = self.actor_headers('open-agent')
        result = await self.post('/tools/list_backends', {}, open_headers)
        self.assertEqual([item['id'] for item in result], ['hosted-primary', 'local-minimal', 'local-step'])
        for item in result:
            self.assertFalse(FORBIDDEN_FIELDS & set(item))

        # Unexpected optional arguments warn and are ignored, returning the same sanitized catalog.
        tolerant = await self.post('/tools/list_backends', {'unexpected': True}, open_headers)
        self.assertEqual([item['id'] for item in tolerant], ['hosted-primary', 'local-minimal', 'local-step'])

        # 2. local_only station identity sees only local backends.
        local_headers = self.actor_headers('local-agent')
        local_result = await self.post('/tools/list_backends', {}, local_headers)
        self.assertEqual([item['id'] for item in local_result], ['local-minimal', 'local-step'])

        # 3. A station snapshot cannot narrow a child inherited from an unrestricted parent.
        local_child = await self.post('/tools/spawn_ephemeral', {'text': 'local work', 'station': 'local-desk'}, open_headers)
        child_result = await self.post('/tools/list_backends', {}, self.child_headers(local_child))
        self.assertEqual([item['id'] for item in child_result], ['hosted-primary', 'local-minimal', 'local-step'])

        # 4. Ephemeral child spawned by local_only parent onto open-desk still inherits local_only restriction.
        inherited_child = await self.post('/tools/spawn_ephemeral', {'text': 'inherited local work', 'station': 'open-desk'}, local_headers)
        inherited_result = await self.post('/tools/list_backends', {}, self.child_headers(inherited_child))
        self.assertEqual([item['id'] for item in inherited_result], ['local-minimal', 'local-step'])

        # 5. Stale disclosure copies cannot overwrite the authoritative agent grant.
        with dbs.transaction(self.app['service']['root']) as db:
            record = dbs.require(db, 'identities', 'open-agent')
            record['disclosure_local_only'] = True
            dbs.put(db, 'identities', 'open-agent', record)
        tainted_result = await self.post('/tools/list_backends', {}, open_headers)
        self.assertEqual([item['id'] for item in tainted_result], ['hosted-primary', 'local-minimal', 'local-step'])

        # 6. agent_tools ceiling hides list_backends from catalog and denies direct calls.
        restricted_headers = self.actor_headers('restricted-agent')
        catalog = await self.post('/tools/catalog', {}, restricted_headers)
        self.assertNotIn('list_backends', {item['name'] for item in catalog})
        await self.post('/tools/list_backends', {}, restricted_headers, status=400)


if __name__ == '__main__':
    unittest.main()
