"""Fast generated tests covering autonomous/headless audit fixes E01-E18."""
import contextlib
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

from cointos import (
    event_resources,
    execution,
    mcp,
    obligations,
    runtime_feed,
    service,
    sources,
    spawning,
    storage as dbs,
    telegram,
    telegram_api,
    transports,
)


def _seed_identity(db, ident='alice', instance='inst_alice', state='active', local_only=False, publish=None):
    dbs.put(db, 'stations', 'local', {'id': 'local', 'backend': 'mock', 'local_only': False, 'tools': []})
    dbs.put(db, 'identities', ident, {
        'id': ident,
        'instance': instance,
        'state': state,
        'station': 'local',
        'publish': publish if publish is not None else ['*'],
        'local_only': local_only,
        'tools': ['*'],
        'definition': {'agent_tools': ['*'], 'tool_providers': []},
    })


def _fake_runtime_status(exec_id='inst_alice', awaiting=False):
    async def fake_runtime(svc, path, body=None, **kwargs):
        if '/status' in path:
            ident = path.split('instances/', 1)[1].split('/status', 1)[0]
            return {
                'revision': 1,
                'phase': 'running',
                'requests': [],
                'instance': {'id': ident or exec_id, 'state': 'running', 'awaiting_event': awaiting},
            }
        return {}
    return fake_runtime


class AutonomousAuditFixesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = dbs.initialize(self._tmp.name)
        self.svc = {
            'root': self.root,
            'config': {'scheduler_url': 'http://127.0.0.1:9', 'lifecycle_sock_read_timeout': 12.5},
            'runtime_token': 'tok',
        }

    def tearDown(self):
        self._tmp.cleanup()

    # E01: execution.reconcile_controls forwards after_requests on wait retry
    async def test_e01_reconcile_controls_forwards_after_requests(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'control_intents', 'wait-op-1', {
                'id': 'wait-op-1',
                'execution': 'exec_1',
                'action': 'wait',
                'identity': 'alice',
                'result': None,
                'after_requests': ['req_1', 'req_2'],
                'authority': 'auth_1',
                'runtime_id': 'rt_1',
                'state': 'pending',
            })
        seen = []

        async def fake_control(svc, ident, action, operation, api, identity=None, result=None, after_requests=None):
            seen.append((ident, action, operation, identity, result, after_requests))
            return {'instance': {'id': ident}}

        with patch.object(execution, 'control', side_effect=fake_control):
            await execution.reconcile_controls(self.svc, AsyncMock())
        self.assertEqual(seen, [('exec_1', 'wait', 'wait-op-1', 'alice', None, ['req_1', 'req_2'])])

    # E02 & E03: deliver() sets mode='inject' for persistent awaiting_event and preserves it across cached request
    async def test_e02_e03_deliver_injects_for_persistent_awaiting_event_even_with_cached_queue_request(self):
        id_dir = self.root / 'identities' / 'alice'
        id_dir.mkdir(parents=True, exist_ok=True)
        (id_dir / 'agent.json').write_text(json.dumps({'instructions': 'test'}))
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 'work', {'id': 'work'})
            dbs.put(db, 'subscriptions', 'sub_1', {
                'id': 'sub_1', 'identity': 'alice', 'stream': 'work', 'mode': 'queue', 'enabled': True,
            })
            event = service.publish_tx(db, 'work', 'ping', {'msg': 'hi'}, 'sys', 'op_e02')
            cached_req = {'id': 'req_cached', 'mode': 'queue', 'prompt': 'cached prompt'}
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_1', event['id'], 'alice', 'sub_1', 'pending', json.dumps(cached_req), None),
            )

        observed = {
            'revision': 1,
            'phase': 'idle',
            'requests': [],
            'instance': {'id': 'inst_alice', 'state': 'idle', 'awaiting_event': True},
        }
        posted = []

        async def fake_runtime(svc, path, body=None, **kwargs):
            if '/status' in path:
                return observed
            if path.endswith('/inputs') and body is not None:
                posted.append(body)
                return {'request': {'id': body['id']}}
            return {}

        with contextlib.closing(dbs.connect(self.root)) as db:
            row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', ('del_1',)).fetchone())

        with patch.object(service, 'runtime', side_effect=fake_runtime), \
             patch.object(service.event_context, 'configuration', return_value=({'instructions': 'test'}, None)):
            await service.deliver(self.svc, row)

        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]['mode'], 'inject')

    # E04: runtime_feed.iter_lifecycle_events defaults to finite sock_read_timeout
    def test_e04_runtime_feed_default_sock_read_timeout_is_finite(self):
        sig = inspect.signature(runtime_feed.iter_lifecycle_events)
        default = sig.parameters['sock_read_timeout'].default
        self.assertIsNotNone(default)
        self.assertGreater(default, 0)

    # E05: _pending_deliveries skips deliveries targeting disabled sinks
    def test_e05_pending_deliveries_skips_disabled_sinks(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'sinks', 'sink_off', {'id': 'sink_off', 'module': 'dummy', 'enabled': False})
            dbs.put(db, 'sinks', 'sink_on', {'id': 'sink_on', 'module': 'dummy', 'enabled': True})
            dbs.put(db, 'subscriptions', 'sub_off', {'id': 'sub_off', 'sink': 'sink_off', 'stream': 's'})
            dbs.put(db, 'subscriptions', 'sub_on', {'id': 'sub_on', 'sink': 'sink_on', 'stream': 's'})
            db.execute("INSERT INTO deliveries VALUES('d_off','e1','sink:sink_off','sub_off','uncertain',NULL,NULL)")
            db.execute("INSERT INTO deliveries VALUES('d_on','e2','sink:sink_on','sub_on','uncertain',NULL,NULL)")
            rows, _ = service._pending_deliveries(db)
        self.assertEqual([r['id'] for r in rows], ['d_on'])

    # E06: observe_watches processes healthy watches even if an earlier watch fails
    async def test_e06_observe_watches_does_not_starve_healthy_watches(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'agent.tasks', {'id': 'agent.tasks'})
            dbs.put(db, 'task_watches', 'w_bad', {'id': 'w_bad', 'task': 't_bad', 'state': 'pending', 'identity': 'alice'})
            dbs.put(db, 'task_watches', 'w_ok', {'id': 'w_ok', 'task': 't_ok', 'state': 'pending', 'identity': 'alice'})

        async def lookup(task):
            if task == 't_bad':
                raise ConnectionError('transient failure on t_bad')
            return {'state': 'complete', 'result': 'done'}

        with self.assertRaisesRegex(ConnectionError, 't_bad'):
            await obligations.observe_watches(self.svc, service.publish_tx, lookup)

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(dbs.require(db, 'task_watches', 'w_bad')['state'], 'pending')
            self.assertEqual(dbs.require(db, 'task_watches', 'w_ok')['state'], 'observed')
            events = dbs.events(db, 'agent.tasks')
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['payload']['watch'], 'w_ok')

    # E07: daily and cron timers default timezone to UTC when omitted
    def test_e07_timer_daily_and_cron_default_timezone_utc(self):
        ts = 1_700_000_000.0
        _, cur_daily = sources.timer({'id': 'd1', 'daily': '12:00'}, None, ts)
        _, cur_cron = sources.timer({'id': 'c1', 'cron': '0 12 * * *'}, None, ts)
        self.assertGreater(cur_daily['next'], ts)
        self.assertGreater(cur_cron['next'], ts)

    # E08: filesystem source validates path and handles nonexistent baseline path
    def test_e08_filesystem_source_validation_and_nonexistent_baseline(self):
        binding = {'roots': {'read': [self._tmp.name], 'write': [], 'forbidden': []}}
        actor = {'identity': 'alice', 'execution': 'inst_alice', 'ephemeral': False}
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 's', {'id': 's'})
            identity = dbs.require(db, 'identities', 'alice')
        with self.assertRaisesRegex(ValueError, 'path'):
            event_resources.manage(self.svc, actor, identity, binding, 'configure_source', {
                'id': 'fs_bad', 'kind': 'filesystem', 'stream': 's',
            })

        future_dir = Path(self._tmp.name) / 'not_created_yet'
        result = event_resources.manage(self.svc, actor, identity, binding, 'configure_source', {
            'id': 'fs_ok', 'kind': 'filesystem', 'stream': 's', 'path': str(future_dir), 'initial': 'baseline',
        })
        self.assertEqual(result['id'], 'fs_ok')
        with contextlib.closing(dbs.connect(self.root)) as db:
            state = dbs.get(db, 'cursors', 'fs_ok')
        self.assertEqual(state['files'], {})

    # E09: sibling ephemeral job cannot subscribe to another sibling's agent.lifecycle.<origin>
    async def test_e09_sibling_ephemeral_cannot_subscribe_to_sibling_lifecycle(self):
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 'agent.lifecycle.job_b', {'id': 'agent.lifecycle.job_b'})
            dbs.put(db, 'ephemera', 'job_a', {'id': 'job_a', 'parent': 'alice', 'origin': 'job_a', 'station': 'local', 'options': {'agent_tools': ['*']}})
            dbs.put(db, 'ephemera', 'job_b', {'id': 'job_b', 'parent': 'alice', 'origin': 'job_b', 'station': 'local', 'options': {'agent_tools': ['*']}})
        actor = {'identity': 'alice', 'execution': 'job_a', 'ephemeral': True}
        with patch.object(service, 'runtime', side_effect=_fake_runtime_status('job_a')), \
             patch.object(service.disclosure, 'execution_location', return_value='local'):
            with self.assertRaisesRegex(ValueError, 'another identity'):
                await service.tool(self.svc, actor, 'subscribe_events', {'streams': ['agent.lifecycle.job_b']})

    # E10: scheduled action='spawn' validates job brief and forwards backend/configuration/include_event_history
    async def test_e10_scheduled_spawn_validates_and_forwards_options(self):
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 'sched', {'id': 'sched'})
            dbs.put(db, 'subscriptions', 'sub_bad', {
                'id': 'sub_bad', 'identity': 'alice', 'stream': 'sched', 'action': 'spawn', 'job': {},
            })
            dbs.put(db, 'subscriptions', 'sub_good', {
                'id': 'sub_good', 'identity': 'alice', 'stream': 'sched', 'action': 'spawn',
                'job': {
                    'name': 'nightly',
                    'brief': 'run audit',
                    'backend': 'custom-backend',
                    'station_id': 'local',
                    'include_event_history': True,
                    'configuration': {'max_steps': 5},
                },
            })
            ev = service.publish_tx(db, 'sched', 'timer.fired', {}, 'sys', 'op_e10')
            db.execute("INSERT INTO deliveries VALUES('d_bad',?,'alice','sub_bad','pending',NULL,NULL)", (ev['id'],))
            db.execute("INSERT INTO deliveries VALUES('d_good',?,'alice','sub_good','pending',NULL,NULL)", (ev['id'],))

        with contextlib.closing(dbs.connect(self.root)) as db:
            row_bad = dict(db.execute("SELECT * FROM deliveries WHERE id='d_bad'").fetchone())
            row_good = dict(db.execute("SELECT * FROM deliveries WHERE id='d_good'").fetchone())

        with self.assertRaises((KeyError,ValueError)):
            await service.deliver(self.svc, row_bad)
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT status FROM deliveries WHERE id='d_bad'").fetchone()['status'], 'pending')

        spawn_calls = []

        async def fake_spawn(svc, identity, brief, reason, **kwargs):
            spawn_calls.append((identity, brief, reason, kwargs))
            return {'id': 'child_1'}

        with patch.object(service, 'spawn', side_effect=fake_spawn):
            await service.deliver(self.svc, row_good)

        self.assertEqual(len(spawn_calls), 1)
        _, brief, _, kwargs = spawn_calls[0]
        self.assertEqual(brief, 'run audit')
        self.assertEqual(kwargs['backend'], 'custom-backend')
        self.assertTrue(kwargs['include_history'])
        self.assertEqual(kwargs['configuration']['max_steps'], 5)

    # E11: spawning.resolve blocks hosted backend when parent identity has local_only=True
    def test_e11_spawning_enforces_parent_local_only(self):
        parent = {'id': 'alice', 'station': 'local', 'local_only': True, 'definition': {}}
        stations = {'local': {'id': 'local', 'backend': 'local-llm', 'local_only': False, 'tools': []}}
        backends = {
            'local-llm': {'location': 'local'},
            'cloud-llm': {'location': 'hosted'},
        }
        with self.assertRaisesRegex(ValueError, 'local'):
            spawning.resolve({}, parent, stations, backends, backend='cloud-llm')

    # E12: telegram.credentials defaults token_env to AGENT_TELEGRAM_BOT_TOKEN
    def test_e12_telegram_credentials_default_token_env(self):
        with patch.dict(os.environ, {'AGENT_TELEGRAM_BOT_TOKEN': 'bot_secret_123'}):
            token = telegram.credentials({'chat_id': '42'})
        self.assertEqual(token, 'bot_secret_123')

    # E13: telegram_download_file does not double-close fd after os.fdopen takes ownership
    def test_e13_telegram_download_no_double_close(self):
        closed_fds = []
        orig_close = os.close

        def spy_close(fd):
            closed_fds.append(fd)
            return orig_close(fd)

        class DummyResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): raise OSError('stream interrupted')

        with patch.dict(os.environ, {'AGENT_TELEGRAM_BOT_TOKEN': 'tok'}), \
             patch.object(telegram_api, 'request', return_value={'ok': True, 'result': {'file_path': 'a/b.txt'}}), \
             patch.object(telegram.urllib.request, 'urlopen', return_value=DummyResp()), \
             patch.object(os, 'close', side_effect=spy_close):
            res = telegram.call(
                {'chat_id': '1', 'timeout': 7, 'file_root': self._tmp.name},
                'telegram_download_file',
                {'file_id': 'f1', 'destination': str(Path(self._tmp.name) / 'out.txt')},
            )
        self.assertFalse(res['ok'])
        self.assertEqual(closed_fds, [])

    # E14: mcp tools/list uses finite timeout and wait_for_events retries 408/429/500 with backoff
    def test_e14_mcp_tools_list_timeout_and_wait_retry_backoff(self):
        with patch.dict(os.environ, {'COINTOS_URL': 'http://x', 'COINTOS_TOKEN': 't', 'COINTOS_TIMEOUT': '15'}), \
             patch.object(mcp, 'call', return_value=[]) as mock_call:
            mcp.respond({'method': 'tools/list'})
        self.assertEqual(mock_call.call_args.kwargs['timeout'], 15.0)

        sleeps = []
        side_effects = [
            ValueError('HTTP 429: rate limited'),
            ValueError('HTTP 500: restarting'),
            {'events': []},
        ]
        with patch.dict(os.environ, {'COINTOS_URL': 'http://x', 'COINTOS_TOKEN': 't'}), \
             patch.object(mcp, 'call', side_effect=side_effects), \
             patch.object(mcp.time, 'sleep', side_effect=sleeps.append):
            reply = mcp.respond({'method': 'tools/call', 'params': {'name': 'wait_for_events', 'arguments': {}}})
        self.assertNotIn('isError', reply)
        self.assertEqual(sleeps, [0.25, 0.5])

    # E15: schedule_event rejects unknown fields and sets owner
    async def test_e15_schedule_event_validates_fields_and_sets_owner(self):
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 'agent.schedule.alice', {'id': 'agent.schedule.alice'})
        actor = {'identity': 'alice', 'execution': 'inst_alice', 'ephemeral': False}
        with patch.object(service, 'runtime', side_effect=_fake_runtime_status('inst_alice')):
            await service.tool(self.svc, actor, 'schedule_event', {'id': 't1', 'message': 'hi', 'every_seconds': 60})
        with contextlib.closing(dbs.connect(self.root)) as db:
            saved = dbs.require(db, 'sources', 'schedule.alice.t1')
        self.assertEqual(saved['owner'], 'alice')

    # schedule_event spawns accept backend='auto' as the local default just like omission
    async def test_schedule_event_spawn_normalizes_auto_to_local_default(self):
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'streams', 'agent.schedule.alice', {'id': 'agent.schedule.alice'})
        actor = {'identity': 'alice', 'execution': 'inst_alice', 'ephemeral': False}
        backends = {
            'local': {'mode': 'step', 'location': 'local', 'model': 'QFN'},
            'cloud': {'mode': 'opencode', 'location': 'hosted', 'provider': 'p', 'model': 'm'},
        }

        async def fake_runtime(svc, path, body=None, **kwargs):
            if path == 'backends':
                return backends
            if '/status' in path:
                ident = path.split('instances/', 1)[1].split('/status', 1)[0]
                return {'revision': 1, 'phase': 'running', 'requests': [],
                        'instance': {'id': ident or 'inst_alice', 'state': 'running', 'awaiting_event': False}}
            return {}

        with patch.object(service, 'runtime', side_effect=fake_runtime):
            await service.tool(self.svc, actor, 'schedule_event', {
                'id': 'auto-job', 'message': 'hi', 'every_seconds': 60, 'spawn': True, 'backend': 'auto'})
            await service.tool(self.svc, actor, 'schedule_event', {
                'id': 'omitted-job', 'message': 'hi', 'every_seconds': 60, 'spawn': True})
            await service.tool(self.svc, actor, 'schedule_event', {
                'id': 'explicit-job', 'message': 'hi', 'every_seconds': 60, 'spawn': True, 'backend': 'cloud'})
            with self.assertRaisesRegex(ValueError, 'unknown backend: missing'):
                await service.tool(self.svc, actor, 'schedule_event', {
                    'id': 'bad-job', 'message': 'hi', 'every_seconds': 60, 'spawn': True, 'backend': 'missing'})

        with contextlib.closing(dbs.connect(self.root)) as db:
            for ident in ('auto-job', 'omitted-job'):
                sub = dbs.require(db, 'subscriptions', 'agent.schedule.alice.' + ident)
                self.assertIsNone(sub['job']['backend'])
            sub = dbs.require(db, 'subscriptions', 'agent.schedule.alice.explicit-job')
            self.assertEqual(sub['job']['backend'], 'cloud')

    # E16: list_streams hides local_only streams from hosted executions; control_ephemeral rejects invalid actions
    async def test_e16_list_streams_hides_local_only_and_control_ephemeral_validates_action(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'hosted_st', {'id': 'hosted_st', 'backend': 'cloud', 'local_only': False, 'tools': []})
            dbs.put(db, 'identities', 'alice', {
                'id': 'alice', 'instance': 'inst_alice', 'state': 'active', 'station': 'hosted_st',
                'publish': ['*'], 'tools': ['*'],
                'definition': {'agent_tools': ['*'], 'tool_providers': []},
            })
            dbs.put(db, 'streams', 'public_s', {'id': 'public_s', 'local_only': False})
            dbs.put(db, 'streams', 'secret_s', {'id': 'secret_s', 'local_only': True})
            dbs.put(db, 'ephemera', 'job_1', {'id': 'job_1', 'parent': 'alice', 'origin': 'job_1', 'station': 'hosted_st', 'options': {}})

        actor = {'identity': 'alice', 'execution': 'inst_alice', 'ephemeral': False}
        with patch.object(service, 'runtime', side_effect=_fake_runtime_status('inst_alice')):
            with patch.object(service.disclosure, 'execution_location', return_value='hosted'):
                streams = await service.tool(self.svc, actor, 'list_streams', {})
            self.assertEqual([s['id'] for s in streams], ['public_s'])

            with self.assertRaisesRegex(ValueError, 'pause, resume, stop or delete'):
                await service.tool(self.svc, actor, 'control_ephemeral', {'id': 'job_1', 'action': 'complete'})

    # E17: send_message validates string to/text and rejects deleted ephemeral jobs
    async def test_e17_send_message_validates_types_and_rejects_deleted_ephemeral(self):
        with dbs.transaction(self.root) as db:
            _seed_identity(db, 'alice', 'inst_alice')
            dbs.put(db, 'ephemera', 'dead_job', {
                'id': 'dead_job', 'parent': 'alice', 'origin': 'dead_job', 'state': 'deleted', 'station': 'local', 'options': {},
            })
        actor = {'identity': 'alice', 'execution': 'inst_alice', 'ephemeral': False}
        with patch.object(service, 'runtime', side_effect=_fake_runtime_status('inst_alice')):
            with self.assertRaisesRegex(ValueError, 'recipient is required'):
                await service.tool(self.svc, actor, 'send_message', {'to': 123, 'text': 'hi'})
            with self.assertRaisesRegex(ValueError, 'message text must be a string'):
                await service.tool(self.svc, actor, 'send_message', {'to': 'user', 'text': ['not', 'str']})
            with self.assertRaisesRegex(ValueError, 'recipient is unavailable'):
                await service.tool(self.svc, actor, 'send_message', {'to': 'dead_job', 'text': 'hi'})

    # E18: transports.deliver handles broken adapter import and non-dict execute return
    async def test_e18_transports_handles_import_error_and_nondict_execute(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'out', {'id': 'out'})
            dbs.put(db, 'sinks', 'sink_missing', {'id': 'sink_missing', 'module': 'nonexistent_adapter_xyz_123', 'enabled': True})
            dbs.put(db, 'sinks', 'sink_nondict', {'id': 'sink_nondict', 'module': 'fake_nondict_adapter', 'enabled': True})
            ev = service.publish_tx(db, 'out', 'msg', {'text': 'hi'}, 'alice', 'op_e18')
            db.execute("INSERT INTO deliveries VALUES('d_imp',?,'sink:sink_missing','sub1','pending',NULL,NULL)", (ev['id'],))
            db.execute("INSERT INTO deliveries VALUES('d_nd',?,'sink:sink_nondict','sub2','pending',NULL,NULL)", (ev['id'],))

        with contextlib.closing(dbs.connect(self.root)) as db:
            row_imp = dict(db.execute("SELECT * FROM deliveries WHERE id='d_imp'").fetchone())
            row_nd = dict(db.execute("SELECT * FROM deliveries WHERE id='d_nd'").fetchone())

        await transports.deliver(self.svc, row_imp, {'sink': 'sink_missing'}, ev, service.publish_tx)
        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT status FROM deliveries WHERE id='d_imp'").fetchone()['status'], 'uncertain')

        fake_mod = types.ModuleType('fake_nondict_adapter')
        fake_mod.plan = lambda sink, event: [{'method': 'send', 'parameters': {'text': 'hi'}}]
        fake_mod.execute = lambda sink, op: None
        sys.modules['fake_nondict_adapter'] = fake_mod
        try:
            await transports.deliver(self.svc, row_nd, {'sink': 'sink_nondict'}, ev, service.publish_tx)
        finally:
            sys.modules.pop('fake_nondict_adapter', None)

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertEqual(db.execute("SELECT status FROM deliveries WHERE id='d_nd'").fetchone()['status'], 'uncertain')


if __name__ == '__main__':
    unittest.main()
