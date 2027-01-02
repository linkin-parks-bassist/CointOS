"""Tests for cointos.dashboard metadata projection and HTML page."""
import asyncio
import json
import re
import unittest
from pathlib import Path
import tempfile

from cointos import dashboard
from cointos import storage as dbs


class DashboardTests(unittest.TestCase):
    def test_schedule_labels(self):
        rows = dashboard._schedule_views([
            {'id': 'nightly', 'daily': '02:30', 'timezone': 'Australia/Sydney'},
            {'id': 'repeat', 'every_seconds': 900},
            {'id': 'single', 'at': 1700050000},
        ], {})
        self.assertEqual([row['label'] for row in rows],
                         ['Daily at 2:30am Sydney time', 'Every 15 minutes', 'One-time'])

    def test_human_schedule_projection(self):
        for opaque in ('47 11 * * 1-5', 'Check mail 47 11 * * 1-5', 'schedule.coin.check', 'event_12345678'):
            projected, = dashboard._schedule_views([
                dict(id='schedule.coin.check', cron='47 11 * * 1-5', public_purpose=opaque)], {})
            self.assertEqual(projected['purpose'], 'Check')
        for expression, expected in [
                ('47 11 * * 1-5', 'Weekdays at 11:47am'), ('0 18 * * wed', 'Wednesdays at 6:00pm'),
                ('0 9,15 * * *', 'Daily at 9:00am and 3:00pm'), ('0 9 */2 * *', 'On odd dates at 9:00am'),
                ('*/15 * * * *', 'Daily, every 15 minutes'), ('0 0 1 * mon', 'On day 1 of the month or Mondays at 12:00am')]:
            row, = dashboard._schedule_views([dict(id='schedule.coin.test', cron=expression,
                public_purpose='Check for updates', message='secret')], {})
            self.assertEqual(row['label'], expected + ' UTC')
            self.assertEqual((row['purpose'], row['owner']), ('Check for updates', 'Coin'))
            self.assertNotIn('secret', str(row))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = dbs.initialize(Path(self.tmp.name) / 'state')
        self.service = {
            'root': self.root,
            'config': {'scheduler_url': 'http://127.0.0.1:9999'},
            'token': 'CANARY_SERVICE_ADMIN_TOKEN_999',
            'runtime_token': 'CANARY_RUNTIME_SECRET_TOKEN_888',
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_routine_refresh_and_requeue_events_are_neutral_activity(self):
        now = 1000.0
        tail = [
            {'id': 'ev1', 'type': 'context.refreshed', 'at': now - 30, 'publisher': 'runtime',
             'subject': 'alpha', 'execution': 'inst-new'},
            {'id': 'ev2', 'type': 'ephemeral.requeued', 'at': now - 20, 'publisher': 'runtime',
             'subject': 'job-1', 'execution': 'job-1'},
            {'id': 'ev3', 'type': 'execution.request.requeued', 'at': now - 10, 'publisher': 'runtime',
             'subject': 'alpha', 'execution': 'inst-new'},
        ]
        recent, probe, last_active, alerts = dashboard._event_views(tail, now)
        self.assertEqual(alerts, [])
        self.assertEqual([event['type'] for event in recent],
                         ['context.refreshed', 'ephemeral.requeued', 'execution.request.requeued'])
        self.assertIsNone(probe)
        self.assertEqual(last_active['alpha'], now - 10)
        page = dashboard.page()
        self.assertIn("const ROUTINE_TYPES = ['context.refreshed', 'execution.request.requeued', 'ephemeral.requeued']", page)

    def _seed_state(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st-main', {
                'id': 'st-main',
                'directory': '/srv/work',
                'read_paths': ['/srv/work', '/srv/shared'],
                'write_paths': ['/srv/work/out'],
                'knowledge': True,
                'commands': ['pytest'],
                'network': False,
                'mcp': {
                    'cointos': {
                        'type': 'local',
                        'command': ['python', '-m', 'cointos.mcp'],
                        'environment': {'COINTOS_TOKEN': 'CANARY_MCP_ENV_TOKEN_777'},
                    },
                    'docs-readonly': {
                        'type': 'local',
                        'environment': {'API_SECRET': 'CANARY_MCP_API_SECRET_666'},
                    },
                },
                'grants': [
                    {'scope': 'repo.read', 'mode': 'ro', 'token': 'CANARY_GRANT_TOKEN_555', 'password': 'CANARY_GRANT_PASSWORD_444'},
                    'metrics.emit',
                ],
            })
            for kind in ('identities', 'ephemera'):
                dbs.put(db, kind, 'gone', {'id': 'gone', 'state': 'deleted', 'instance': 'gone'})
            dbs.put(db, 'identities', 'alpha', {
                'id': 'alpha',
                'instance': 'inst-alpha',
                'station': 'st-main',
                'backend': 'local-ollama',
                'state': 'active',
                'compaction': False,
                'bootstrap_context': 'CANARY_BOOTSTRAP_CONTEXT_111',
                'private_tree': '/home/secret/CANARY_PRIVATE_TREE_222',
                'definition': {
                    'id': 'alpha',
                    'name': 'Alpha Ops',
                    'context': 'CANARY_DEFINITION_CONTEXT_333',
                    'history': [{'role': 'user', 'text': 'CANARY_HISTORY_TRANSCRIPT_123'}],
                },
            })
            dbs.put(db, 'identities', 'beta', {
                'id': 'beta',
                'instance': 'inst-beta',
                'station': 'st-missing',
                'backend': 'cloud-gpt',
                'state': 'paused',
                'compaction': True,
                'definition': {'id': 'beta'},
            })
            dbs.put(db, 'ephemera', 'job-1', {
                'id': 'job-1',
                'parent': 'alpha',
                'state': 'running',
                'backend': 'local-ollama',
                'station': 'st-main',
                'created_at': 1700000000.0,
                'condition': 'CANARY_CHILD_CONDITION_TEXT',
                'candidate': {'payload': {'text': 'CANARY_CHILD_EVENT_PAYLOAD'}},
                'request': 'CANARY_CHILD_REQUEST_TEXT',
                'transcript': 'CANARY_CHILD_TRANSCRIPT_TEXT',
            })
            dbs.put(db, 'control_intents', 'ctrl-1', {
                'id': 'ctrl-1',
                'identity': 'alpha',
                'execution': 'inst-alpha',
                'action': 'pause',
                'state': 'staged',
            })
            dbs.put(db, 'control_intents', 'ctrl-2', {
                'id': 'ctrl-2',
                'identity': 'beta',
                'execution': 'inst-beta',
                'action': 'pause',
                'state': 'applied',
            })
            dbs.put(db, 'sources', 'src-ok', {
                'id': 'src-ok',
                'stream': 'user.messages',
                'enabled': True,
                'token': 'CANARY_SOURCE_TOKEN_111',
                'headers': {'Authorization': 'Bearer CANARY_SOURCE_HEADER_222'},
            })
            dbs.put(db, 'sources', 'src-bad', {
                'id': 'src-bad',
                'stream': 'user.messages',
                'enabled': False,
            })
            dbs.put(db, 'source_status', 'src-ok', {'id': 'src-ok', 'ok': True, 'at': 1700000001.0})
            dbs.put(db, 'source_status', 'src-bad', {
                'id': 'src-bad',
                'ok': False,
                'error': 'CANARY_SOURCE_ERROR_CREDENTIAL_LEAK',
            })
            db.execute(
                'INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (
                    'ev-1', 'user.messages', 'message.sent',
                    json.dumps({'text': 'CANARY_EVENT_PAYLOAD_SECRET', 'prompt': 'CANARY_PROMPT_SECRET'}),
                    'mailbox:u1', 1700000002.0, None, 'op-1', 'fp-1',
                ),
            )
            db.execute(
                'INSERT INTO deliveries(id, event, target, subscription, status, request, error) '
                'VALUES(?,?,?,?,?,?,?)',
                ('del-1', 'ev-1', 'alpha', 'sub-1', 'pending', 'CANARY_DELIVERY_REQUEST_TEXT', 'CANARY_DELIVERY_ERROR_TEXT'),
            )
            db.execute(
                'INSERT INTO deliveries(id, event, target, subscription, status, request, error) '
                'VALUES(?,?,?,?,?,?,?)',
                ('del-2', 'ev-1', 'alpha', 'sub-1', 'accepted', 'CANARY_DELIVERY_REQUEST_2', None),
            )
            db.execute(
                'INSERT INTO deliveries(id, event, target, subscription, status, request, error) '
                'VALUES(?,?,?,?,?,?,?)',
                ('del-3', 'ev-1', 'beta', 'sub-2', 'pending', 'CANARY_DELIVERY_REQUEST_3', None),
            )

    def _fake_runtime(self):
        async def runtime(service, action, body=None):
            if action == 'backends':
                return {
                    'local-ollama': {'location': 'local', 'model': 'Qwen3.8-Flash-Next-Halogen'},
                    'cloud-gpt': {'location': 'hosted'},
                }
            if action == 'instances/inst-alpha/status':
                return {
                    'phase': 'running',
                    'revision': 7,
                    'instance': {
                        'state': 'running',
                        'exhausted': False,
                        'transcript': 'CANARY_RUNTIME_TRANSCRIPT',
                        'context': 'CANARY_RUNTIME_CONTEXT',
                        'token': 'CANARY_RUNTIME_INSTANCE_TOKEN',
                    },
                }
            if action == 'instances/inst-beta/status':
                return {
                    'phase': 'paused',
                    'revision': 3,
                    'instance': {'state': 'paused', 'exhausted': True},
                }
            if action == 'instances/job-1/status':
                return {
                    'phase': 'queued',
                    'revision': 2,
                    'instance': {'state': 'queued'},
                }
            raise KeyError(action)
        return runtime

    def test_paired_overview_tracks_running_origins_and_matching_context_holds(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cointos import service

        self._seed_state()
        phases = {'inst-alpha': 'idle', 'job-1': 'running', 'new': 'running', 'nested': 'running',
                  'waiting': 'waiting', 'paused': 'paused', 'queued': 'queued', 'finished': 'running'}
        with dbs.transaction(self.root) as db:
            old = dbs.require(db, 'ephemera', 'job-1')
            dbs.put(db, 'ephemera', 'job-1', dict(old, successor='new'))
            for ident in ('new', 'nested', 'waiting', 'paused', 'queued', 'finished', 'unknown'):
                dbs.put(db, 'ephemera', ident, dict(old, id=ident,
                        backend='openai/gpt-6.3-astra' if ident == 'new' else 'local-ollama',
                        origin='job-1' if ident == 'new' else ident,
                        parent_job='job-1' if ident == 'nested' else None,
                        state='complete' if ident == 'finished' else 'running'))
            dbs.put(db, 'context_controls', 'alpha', dict(state='bound', instance='old',
                    execution='inst-alpha', reason='private reason'))
            dbs.put(db, 'context_controls', 'beta', dict(state='requested', instance='retired'))
            dbs.put(db, 'context_controls', 'execution:new', dict(state='draining', instance='new'))

        async def runtime(state, route, body=None):
            if route == 'backends':
                return {'local-ollama': {'location': 'local', 'model': 'Qwen4-35B'},
                        'openai/gpt-6.3-astra': {'location': 'hosted', 'model': 'ignored'}}
            if route == 'execution-summaries':
                return {key: {'phase': phase} for key, phase in phases.items()}
            return {}

        def overview(paired=True):
            with patch.object(service, 'runtime', runtime):
                response = asyncio.run(service._chat(SimpleNamespace(method='GET'), self.service,
                                     ['dashboard', 'chat', 'overview'], {}, paired=paired))
            self.assertNotIn('private reason', response.text)
            return {row['id']: row for row in json.loads(response.text)['identities']}

        rows = overview()
        self.assertEqual(rows['alpha']['actual_phase'], 'idle')
        self.assertEqual(rows['alpha']['active_children'], 2)
        self.assertTrue(rows['alpha']['refreshing_context'])
        self.assertFalse(rows['beta']['refreshing_context'])
        self.assertEqual(rows['beta']['active_children'], 0)
        self.assertIsNone(rows['job-1']['address'])
        self.assertEqual(rows['new']['address'], 'job-1')
        self.assertEqual(rows['new']['backend'], 'openai/gpt-6.3-astra')
        self.assertIsNone(rows['new']['local_model'])
        self.assertEqual(rows['nested']['backend'], 'local-ollama')
        self.assertEqual(rows['nested']['local_model'], 'Qwen4-35B')
        self.assertEqual(rows['alpha']['backend'], 'local-ollama')
        self.assertEqual(rows['new']['active_children'], 1)
        self.assertTrue(rows['new']['refreshing_context'])
        self.assertEqual(set(overview(False)['alpha']), {'id', 'actual_phase', 'desired_phase'})
        phases.update(new='idle', nested='complete')
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'context_controls', 'alpha', dict(state='complete', instance='inst-alpha'))
        self.service.pop('_dashboard_cache')
        after = overview()['alpha']
        self.assertEqual(after['active_children'], 0)
        self.assertFalse(after['refreshing_context'])

    def test_paired_context_follows_execution_and_reports_controller_readings_only(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cointos import service

        self._seed_state()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'context_controls', 'alpha', dict(state='open', instance='inst-alpha',
                    used=65000, limit=100000, threshold=.72, notice='private notice'))
            dbs.put(db, 'context_controls', 'beta', dict(state='bound', instance='retired',
                    execution='inst-beta', used=98000, limit=100000, threshold=.65))

        async def runtime(state, route, body=None):
            if route == 'backends':
                return {'local-ollama': {'context': 100000}, 'cloud-gpt': {'context': 200000}}
            if route == 'metrics':
                return {'totals': {'requests': 3}, 'instances': {
                    'inst-beta': {'tokens': {'latest': {'prompt_tokens': 3100, 'completion_tokens': 25}}}}}
            return {}

        def overview():
            self.service.pop('_dashboard_cache', None)
            machine = {'instances': {'inst-alpha': {'last_total_tokens': 125},
                                     'job-1': {'last_cache_tokens': 41000, 'last_prefill_tokens': 7000}}}
            with patch.object(service, 'runtime', runtime), patch.object(dashboard.telemetry, 'snapshot', return_value=machine):
                response = asyncio.run(service._chat(SimpleNamespace(method='GET'), self.service,
                                     ['dashboard', 'chat', 'overview'], {}, paired=True))
            self.assertNotIn('private notice', response.text)
            return {row['id']: row['context'] for row in json.loads(response.text)['identities']}

        rows = overview()
        self.assertEqual(rows['alpha'], dict(used=65000, limit=100000, threshold=.72))
        self.assertEqual(rows['beta'], dict(used=3125, limit=200000, threshold=.8))
        self.assertEqual(rows['job-1'], dict(used=48000, limit=100000, threshold=.8))
        self.service['config']['context_guard_threshold'] = .75
        self.assertEqual(overview()['job-1']['threshold'], .75)
        self.service['config']['context_guard_enabled'] = False
        self.assertIsNone(overview()['alpha']['threshold'])

    def test_snapshot_projects_metadata_and_redacts_sensitive_fields(self):
        self._seed_state()
        snap = asyncio.run(dashboard.snapshot(self.service, self._fake_runtime()))

        self.assertEqual(snap['counts']['identities'], 2)
        self.assertEqual(snap['local_models'], {'local-ollama': 'Qwen3.8-Flash-Next-Halogen'})
        self.assertNotIn('gone', [job['id'] for job in snap['children']['items']])
        self.assertEqual(snap['counts']['children'], 1)
        self.assertEqual(snap['counts']['pending_deliveries'], 2)
        self.assertEqual(snap['counts']['deliveries_by_status'], {'pending': 2, 'accepted': 1})
        self.assertEqual(snap['counts']['pending_controls'], 1)
        self.assertEqual(snap['counts']['controls_by_state'], {'staged': 1, 'applied': 1})
        self.assertEqual(
            snap['counts']['sources'],
            {'total': 2, 'enabled': 1, 'healthy': 1, 'unhealthy': 1},
        )

        by_id = {item['id']: item for item in snap['identities']}
        alpha = by_id['alpha']
        self.assertEqual(alpha['name'], 'Alpha Ops')
        self.assertEqual(alpha['desired_phase'], 'active')
        self.assertEqual(alpha['actual_phase'], 'running')
        self.assertEqual(alpha['runtime_revision'], 7)
        self.assertFalse(alpha['exhausted'])
        self.assertEqual(alpha['backend'], 'local-ollama')
        self.assertEqual(alpha['locality'], 'local')
        self.assertFalse(alpha['compaction'])
        self.assertEqual(alpha['counts'], {'pending_deliveries': 1, 'pending_controls': 1, 'children': 1})

        grants = alpha['station_grants']
        self.assertEqual(grants['id'], 'st-main')
        self.assertEqual(grants['directory'], '/srv/work')
        self.assertEqual(grants['read_paths'], ['/srv/work', '/srv/shared'])
        self.assertEqual(grants['write_paths'], ['/srv/work/out'])
        self.assertTrue(grants['knowledge'])
        self.assertEqual(grants['mcp_servers'], ['cointos', 'docs-readonly'])
        self.assertEqual(grants['commands'], ['pytest'])
        self.assertFalse(grants['network'])
        self.assertEqual(grants['grants'], [{'scope': 'repo.read', 'mode': 'ro'}, 'metrics.emit'])

        self.assertEqual(len(alpha['children']), 1)
        child = alpha['children'][0]
        self.assertEqual(child['id'], 'job-1')
        self.assertEqual(child['parent'], 'alpha')
        self.assertEqual(child['desired_phase'], 'running')
        self.assertEqual(child['actual_phase'], 'queued')
        self.assertEqual(child['locality'], 'local')

        beta = by_id['beta']
        self.assertEqual(beta['desired_phase'], 'paused')
        self.assertEqual(beta['actual_phase'], 'paused')
        self.assertTrue(beta['exhausted'])
        self.assertEqual(beta['locality'], 'hosted')
        self.assertEqual(beta['counts'], {'pending_deliveries': 1, 'pending_controls': 0, 'children': 0})

        serialized = json.dumps(snap)
        self.assertNotIn('CANARY_', serialized)

    def test_fresh_snapshot_bypasses_the_short_cache_for_pushed_events(self):
        self._seed_state()
        runtime = self._fake_runtime()
        first = asyncio.run(dashboard.snapshot(self.service, runtime))
        self.assertEqual(next(item for item in first['identities'] if item['id'] == 'alpha')['name'], 'Alpha Ops')
        with dbs.transaction(self.root) as db:
            identity = dbs.require(db, 'identities', 'alpha')
            identity['definition']['name'] = 'Alpha Updated'
            dbs.put(db, 'identities', 'alpha', identity)
        cached = asyncio.run(dashboard.snapshot(self.service, runtime))
        self.assertEqual(next(item for item in cached['identities'] if item['id'] == 'alpha')['name'], 'Alpha Ops')
        fresh = asyncio.run(dashboard.snapshot(self.service, runtime, fresh=True))
        self.assertEqual(next(item for item in fresh['identities'] if item['id'] == 'alpha')['name'], 'Alpha Updated')

    def test_working_agents_carry_content_free_activity_and_the_trigger_of_their_running_turn(self):
        self._seed_state()
        with dbs.transaction(self.root) as db:
            db.execute(
                'INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                ('ev-2', 'agent', 'message.sent', json.dumps({'text': 'CANARY_TRIGGER_TEXT', 'job': 'job-1'}),
                 'beta', 1700000003.0, None, 'op-2', 'fp-2'))
            db.execute('INSERT INTO deliveries(id, event, target, subscription, status, request, error) VALUES(?,?,?,?,?,?,?)',
                       ('del-4', 'ev-2', 'alpha', 'sub-1', 'accepted', 'req-run-1', None))
        base = self._fake_runtime()

        async def runtime(service, action, body=None):
            result = await base(service, action, body)
            if action == 'instances/inst-alpha/status':
                result = dict(result, requests=[{'id': 'req-old', 'state': 'complete'}, {'id': 'req-run-1', 'state': 'running'}],
                              activity={'busy': True, 'doing': 'tool', 'tool': 'bash', 'since': 10.0, 'turn_since': 5.0,
                                        'tools': ['read', 'rm -rf CANARY_TOOL_ARG', 'bash'], 'note': 'CANARY_ACTIVITY'})
            if action == 'instances/inst-beta/status':
                result = dict(result, activity={'busy': True, 'doing': 'CANARY_DOING'})
            return result

        snap = asyncio.run(dashboard.snapshot(self.service, runtime))
        by_id = {item['id']: item for item in snap['identities']}
        self.assertEqual(by_id['alpha']['activity'], {'busy': True, 'doing': 'tool', 'tool': 'bash', 'since': 10.0,
                                                      'turn_since': 5.0})
        self.assertEqual(by_id['alpha']['trigger'], {'type': 'message.sent', 'from': 'beta', 'stream': 'agent', 'job': 'job-1'})
        self.assertIsNone(by_id['beta']['activity'])
        self.assertIsNone(by_id['beta']['trigger'])
        self.assertNotIn('_running', by_id['alpha'])
        self.assertNotIn('CANARY_', json.dumps(snap))

    def test_public_metadata_does_not_expand_arbitrary_nested_grant_fields(self):
        self._seed_state()
        with dbs.transaction(self.root) as db:
            station = dbs.require(db, 'stations', 'st-main')
            station['network'] = {'headers': {'Authorization': 'CANARY_NETWORK_SECRET'}}
            station['grants'] = [{'scope': {'secret': 'CANARY_NESTED_GRANT'}, 'mode': 'read'}]
            dbs.put(db, 'stations', 'st-main', station)
            dbs.put(db, 'sources', 'generated-timer', {
                'id': 'generated-timer', 'kind': 'timer',
                'cron': {'secret': 'CANARY_CRON_EXTENSION'},
                'timezone': {'secret': 'CANARY_ZONE_EXTENSION'},
            })
        snap = asyncio.run(dashboard.snapshot(self.service, self._fake_runtime()))
        self.assertNotIn('CANARY_', json.dumps(snap))
        grants = next(item['station_grants'] for item in snap['identities'] if item['id'] == 'alpha')
        self.assertIsNone(grants['network'])
        self.assertEqual(grants['grants'], [{'mode': 'read'}])

    def test_snapshot_handles_unavailable_runtime(self):
        self._seed_state()

        async def failing_runtime(service, action, body=None):
            raise RuntimeError('runtime offline: CANARY_ERROR_SECRET')

        snap = asyncio.run(dashboard.snapshot(self.service, failing_runtime))
        self.assertEqual(len(snap['identities']), 2)
        for item in snap['identities']:
            self.assertEqual(item['actual_phase'], 'unknown')
            self.assertEqual(item['locality'], 'unknown')
        self.assertEqual(snap['children']['by_phase'], {'unknown': 1})
        self.assertNotIn('CANARY_', json.dumps(snap))

    def test_page_contract_and_security_constraints(self):
        html = dashboard.page()
        self.assertIn('<!DOCTYPE html>', html)
        self.assertIn('[hidden] { display: none !important; }', html)
        self.assertNotIn('type="password"', html)
        self.assertNotIn('Bearer token', html)
        self.assertIn('canControl=Boolean(data.can_control)', html)
        self.assertIn('/dashboard/data?fresh=1', html)
        self.assertIn('visibilitychange', html)
        self.assertIn('!document.hidden', html)
        self.assertIn("stream.addEventListener('activity'", html)
        self.assertIn("stream.addEventListener('state'", html)
        self.assertNotIn('SAMPLE_SECONDS', html)
        self.assertNotIn('setInterval(() => { if (!document.hidden) refresh(); }', html)
        self.assertIn("'/dashboard/control/'", html)
        self.assertIn('crypto.randomUUID()', html)
        for action in ("'pause'", "'resume'", "'stop'"):
            self.assertIn(action, html)

        # Token must be memory-only (never persisted in browser storage or cookies).
        for forbidden_storage in ('localStorage', 'sessionStorage', 'document.cookie', 'indexedDB'):
            self.assertNotIn(forbidden_storage, html)

        # Self-contained HTML: no external CDNs or remote URLs.
        self.assertIsNone(re.search(r'https?://', html))
        self.assertNotIn('<script src=', html)
        self.assertNotIn('<link ', html)


    def test_metrics_lifecycle_and_schedules_metadata_with_generated_sentinels(self):
        import secrets

        def sentinel(label):
            return f'SENTINEL_{label}_{secrets.token_hex(8)}'

        s_event_payload = sentinel('EVENT_PAYLOAD')
        s_sched_message = sentinel('SCHED_MESSAGE')
        s_sched_tasks = sentinel('SCHED_TASKS')
        s_metric_prompt = sentinel('METRIC_PROMPT')
        s_metric_token = sentinel('METRIC_TOKEN')

        self._seed_state()
        with dbs.transaction(self.root) as db:
            db.execute(
                'INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (
                    'ev-latest', 'runtime.lifecycle', 'instance.resumed',
                    json.dumps({'private_payload': s_event_payload}),
                    'runtime', 1700000999.5, None, 'op-latest', 'fp-latest',
                ),
            )
            dbs.put(db, 'sources', 'schedule.alpha.morning', {
                'id': 'schedule.alpha.morning',
                'kind': 'timer',
                'enabled': True,
                'cron': '0 9 * * 1-5',
                'timezone': 'UTC',
                'message': s_sched_message,
                'tasks': [s_sched_tasks],
            })
            dbs.put(db, 'cursors', 'schedule.alpha.morning', {'next': 1700050000.0})

        base_runtime = self._fake_runtime()

        async def runtime_with_metrics(service, action, body=None):
            if action == 'metrics':
                return {
                    'totals': {
                        'requests': 3,
                        'completed': 2,
                        'failed': 1,
                        'uncertain': 0,
                        'queued': 0,
                        'wall_seconds_avg': 2.5,
                        'first_output_seconds_avg': 0.4,
                        'cache_reuse_ratio': 0.5,
                        'tokens': {
                            'total': {'prompt_tokens': 200, 'completion_tokens': 80, 'total_tokens': 280, 'cached_tokens': 100},
                            'latest': {'prompt_tokens': 100, 'completion_tokens': 40, 'total_tokens': 140, 'cached_tokens': 50},
                        },
                        'prompt': s_metric_prompt,
                    },
                    'instances': {
                        'inst-alpha': {
                            'instance': 'inst-alpha',
                            'backend': 'local-ollama',
                            'location': 'local',
                            'requests': 3,
                            'completed': 2,
                            'failed': 1,
                            'uncertain': 0,
                            'queued': 0,
                            'wall_seconds_avg': 2.5,
                            'first_output_seconds_avg': 0.4,
                            'cache_reuse_ratio': 0.5,
                            'tokens': {
                                'total': {'prompt_tokens': 200, 'completion_tokens': 80, 'total_tokens': 280, 'cached_tokens': 100},
                                'latest': {'prompt_tokens': 100, 'completion_tokens': 40, 'total_tokens': 140, 'cached_tokens': 50},
                            },
                            'token': s_metric_token,
                        },
                    },
                }
            return await base_runtime(service, action, body)

        snap = asyncio.run(dashboard.snapshot(self.service, runtime_with_metrics))

        self.assertTrue(snap['metrics']['available'])
        self.assertEqual(snap['metrics']['status'], 'available')
        self.assertEqual(snap['metrics']['totals']['requests'], 3)
        self.assertAlmostEqual(snap['metrics']['totals']['cache_reuse_ratio'], 0.5)
        self.assertEqual(snap['metrics']['instances']['inst-alpha']['backend'], 'local-ollama')

        self.assertEqual(snap['lifecycle']['latest'], {
            'id': 'ev-latest',
            'type': 'instance.resumed',
            'at': 1700000999.5,
            'publisher': 'runtime',
            'subject': None,
        })
        self.assertEqual(set(snap['lifecycle']['latest'].keys()), {'id', 'type', 'at', 'publisher', 'subject'})

        self.assertEqual(len(snap['schedules']), 1)
        self.assertEqual(snap['schedules'][0], {
            'id': 'schedule.alpha.morning',
            'kind': 'timer',
            'enabled': True,
            'cron': '0 9 * * 1-5',
            'label': 'Weekdays at 9:00am UTC',
            'purpose': 'Morning', 'owner': 'Alpha', 'owner_id': 'alpha',
            'timezone': 'UTC',
            'next_due': 1700050000.0,
            'finished': False,
        })

        serialized = json.dumps(snap)
        for forbidden in (s_event_payload, s_sched_message, s_sched_tasks, s_metric_prompt, s_metric_token, 'CANARY_'):
            self.assertNotIn(forbidden, serialized)

    def test_metrics_explicit_unavailable_when_no_counters(self):
        self._seed_state()
        base_runtime = self._fake_runtime()

        async def runtime_empty_metrics(service, action, body=None):
            if action == 'metrics':
                return {'totals': {'requests': 0}, 'instances': {}}
            return await base_runtime(service, action, body)

        snap_empty = asyncio.run(dashboard.snapshot(self.service, runtime_empty_metrics))
        self.assertFalse(snap_empty['metrics']['available'])
        self.assertEqual(snap_empty['metrics']['status'], 'unavailable')
        self.assertIsNone(snap_empty['metrics']['totals'])

        snap_missing = asyncio.run(dashboard.snapshot(self.service, base_runtime))
        self.assertFalse(snap_missing['metrics']['available'])
        self.assertEqual(snap_missing['metrics']['status'], 'unavailable')
        self.assertIn('unavailable', dashboard.page())

    def test_external_session_projects_live_and_dead_pid_phases(self):
        import os
        self._seed_state()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'ext_live', {
                'id': 'ext_live', 'parent': '__interactive__', 'state': 'active',
                'driver': 'external', 'pid': os.getpid(), 'backend': 'github-copilot/default',
                'title': 'Live External',
            })
            dbs.put(db, 'ephemera', 'ext_dead', {
                'id': 'ext_dead', 'parent': '__interactive__', 'state': 'active',
                'driver': 'external', 'pid': 999999999, 'backend': 'github-copilot/default',
                'title': 'Dead External',
            })
        snap = asyncio.run(dashboard.snapshot(self.service, self._fake_runtime()))
        by_id = {c['id']: c for c in snap['children']['items']}
        self.assertEqual(by_id['ext_live']['actual_phase'], 'active')
        self.assertEqual(by_id['ext_dead']['actual_phase'], 'complete')
        self.assertIn("p === 'active'", dashboard.page())

    def test_event_tail_drives_activity_alerts_probe_and_finished_timers(self):
        import secrets, time
        secret = 'SENTINEL_PAYLOAD_' + secrets.token_hex(8)
        self._seed_state()
        now = time.time()
        rows = [
            ('ev-probe', 'system.health.probe', 'health.probe', {}, 'system', now - 30),
            ('ev-alert-old', 'system.health', 'service.unresponsive', {'summary': secret}, 'system', now - 7200),
            ('ev-alert', 'system.health', 'service.unresponsive', {'summary': secret}, 'system', now - 600),
            ('ev-alert-2', 'system.health', 'service.unresponsive', {'summary': secret}, 'system', now - 300),
            ('ev-run', 'agent.lifecycle', 'execution.request.running', {'identity': 'alpha', 'execution': 'inst-alpha', 'text': secret}, 'runtime', now - 120),
            ('ev-bad', 'agent.lifecycle', 'execution.request.running', None, 'runtime', now - 60),
        ]
        with dbs.transaction(self.root) as db:
            for ident, stream, kind, payload, publisher, at in rows:
                db.execute('INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                           'VALUES(?,?,?,?,?,?,?,?,?)',
                           (ident, stream, kind, 'not json' if payload is None else json.dumps(payload), publisher, at, None, 'op-' + ident, 'fp-' + ident))
            dbs.put(db, 'sources', 'once.fired', {'id': 'once.fired', 'kind': 'timer', 'enabled': True, 'at': '2026-01-01T00:00:00Z'})
            dbs.put(db, 'cursors', 'once.fired', {'next': now - 86400, 'finished': True})
            dbs.put(db, 'control_intents', 'ctl-refused', {'id': 'ctl-refused', 'identity': 'alpha', 'state': 'refused'})
        snap = asyncio.run(dashboard.snapshot(self.service, self._fake_runtime()))
        self.assertAlmostEqual(snap['health']['last_probe_at'], now - 30, places=3)
        self.assertEqual([(a['type'], a['count']) for a in snap['health']['alerts']], [('service.unresponsive', 2)])
        self.assertNotIn('health.probe', [event['type'] for event in snap['lifecycle']['recent']])
        running = next(event for event in snap['lifecycle']['recent'] if event['id'] == 'ev-run')
        self.assertEqual(running['subject'], 'alpha')
        alpha = next(item for item in snap['identities'] if item['id'] == 'alpha')
        self.assertAlmostEqual(alpha['last_active'], now - 120, places=3)
        fired = next(item for item in snap['schedules'] if item['id'] == 'once.fired')
        self.assertTrue(fired['finished'])
        # The seeded pending control still counts; a refused one is terminal.
        self.assertEqual(snap['counts']['controls_by_state'].get('refused'), 1)
        self.assertEqual(snap['counts']['pending_controls'], 1)
        self.assertNotIn(secret, json.dumps(snap))

    def test_turn_triggers_extracts_id_from_json_delivery_request_without_keyerror(self):
        import time
        self._seed_state()
        now = time.time()
        with dbs.transaction(self.root) as db:
            db.execute(
                'INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                ('ev-json-req', 'agent.messages', 'message.sent', json.dumps({'to': 'alpha', 'text': 'secret'}),
                 'peer', now, None, 'op-json-req', 'fp-json-req'),
            )
            db.execute(
                'INSERT INTO events(id, stream, type, payload, publisher, at, causation, operation, fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                ('ev-plain-req', 'agent.jobs', 'ephemeral.complete', json.dumps({'job': 'job-9'}),
                 'runtime', now + 1, None, 'op-plain-req', 'fp-plain-req'),
            )
            db.execute(
                'INSERT INTO deliveries(id, event, target, subscription, status, request, error) VALUES(?,?,?,?,?,?,?)',
                ('del-json', 'ev-json-req', 'alpha', 'sub-1', 'accepted',
                 json.dumps({'id': 'delivery_json_1', 'text': 'do not leak'}), None),
            )
            db.execute(
                'INSERT INTO deliveries(id, event, target, subscription, status, request, error) VALUES(?,?,?,?,?,?,?)',
                ('del-plain', 'ev-plain-req', 'beta', 'sub-2', 'accepted', 'delivery_plain_1', None),
            )
        triggers = dashboard._turn_triggers(
            self.service,
            {'delivery_json_1': 'alpha', 'delivery_plain_1': 'beta'},
        )
        self.assertEqual(triggers['alpha'], {'type': 'message.sent', 'from': 'peer', 'stream': 'agent.messages', 'job': None})
        self.assertEqual(triggers['beta'], {'type': 'ephemeral.complete', 'from': 'runtime', 'stream': 'agent.jobs', 'job': 'job-9'})
        self.assertNotIn('do not leak', json.dumps(triggers))

if __name__ == '__main__':
    unittest.main()
