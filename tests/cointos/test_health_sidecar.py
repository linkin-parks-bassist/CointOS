"""Tests for the independent CointOS health sidecar."""
import json
import io
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos import health_sidecar


class HealthSidecarTests(unittest.TestCase):
    def test_diagnostic_router_avoids_provider_named_in_auth_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'controller.json').write_text(json.dumps({'config':{'backends':{
                'openai/gpt-6.1-sol':{'mode':'opencode','location':'hosted','provider':'openai','model':'gpt-6.1-sol'},
                'github-copilot/claude-sonnet-5.5':{'mode':'opencode','location':'hosted','provider':'github-copilot','model':'claude-sonnet-5.5'},
                'opencode-go/deepseek-v4.1-flash':{'mode':'opencode','location':'hosted','provider':'opencode-go','model':'deepseek-v4.1-flash'},
                'local':{'mode':'step','location':'local','model':'QFN'},
            }}}))
            event={'details':{'reason':'access_refused','backend':'openai/gpt-6.1-sol'}}
            models=health_sidecar.diagnostic_candidates(event,'openai/gpt-6.1-sol',root/'state.sqlite3')
            self.assertEqual(models,['opencode-go/deepseek-v4.1-flash'])

    def test_diagnostic_first_error_falls_back_even_when_cli_returns_zero(self):
        class Process:
            def __init__(self,output,code=0):self.stdout=io.StringIO(output);self.code=code
            def wait(self):return self.code
        first=Process('Error: This ChatGPT sign-in has expired or was revoked. Connect again.\n')
        second=Process(json.dumps({'type':'text','part':{'text':'Diagnostic started'}})+'\n')
        with patch.object(health_sidecar,'diagnostic_candidates',return_value=['openai/sol','github-copilot/sonnet']), \
             patch.object(health_sidecar.subprocess,'Popen',side_effect=[first,second]) as launch:
            self.assertEqual(health_sidecar.run_diagnostic({},'diagnose'),0)
            self.assertEqual(launch.call_count,2)
            self.assertIn('github-copilot/sonnet',launch.call_args.args[0])
            for call in launch.call_args_list:
                self.assertEqual(call.kwargs['env']['COINTOS_HEALTH_DIAGNOSTIC_DEPTH'], '1')
                self.assertEqual(len(call.kwargs['pass_fds']), 1)

    def test_diagnostic_never_replays_after_tool_attempt(self):
        output=json.dumps({'type':'tool_use','part':{'tool':'shell'}})+'\nError: authentication refused\n'
        process=type('Process',(),{'stdout':io.StringIO(output),'wait':lambda self:1})()
        with patch.object(health_sidecar,'diagnostic_candidates',return_value=['openai/sol','github-copilot/sonnet']), \
             patch.object(health_sidecar.subprocess,'Popen',return_value=process) as launch:
            self.assertEqual(health_sidecar.run_diagnostic({},'diagnose'),1)
            self.assertEqual(launch.call_count,1)

    def test_session_record_is_retained_and_reply_resumes_exact_conversation(self):
        output = json.dumps({'type': 'text', 'sessionID': 'ses_health',
                             'part': {'text': 'Repair complete'}}) + '\n'
        process = type('Process', (), {'stdout': io.StringIO(output), 'wait': lambda self: 0})()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(health_sidecar, 'DEFAULT_STATE_DIR', Path(tmp)), \
             patch.object(health_sidecar, 'diagnostic_candidates', return_value=['opencode/gemini-4-neon']), \
             patch.object(health_sidecar.subprocess, 'Popen', return_value=process) as launch:
            event = {'id': 'health_test', 'type': 'service.down', 'target': 'example', 'summary': 'Example down'}
            self.assertEqual(health_sidecar.run_diagnostic(event, 'diagnose'), 0)
            self.assertIn('--auto', launch.call_args.args[0])
            records = health_sidecar.diagnostic_sessions(Path(tmp))
            self.assertEqual(records[0]['incident'], 'health_test')
            with patch.object(health_sidecar.subprocess, 'call', return_value=0) as resume:
                self.assertEqual(health_sidecar.reply_diagnostic('explain the fix', 'health_test', Path(tmp)), 0)
                self.assertIn('ses_health', resume.call_args.args[0])
                self.assertIn('--auto', resume.call_args.args[0])
                self.assertEqual(resume.call_args.args[0][-1], 'explain the fix')
                self.assertEqual(resume.call_args.kwargs['cwd'], tmp)
                self.assertEqual(resume.call_args.kwargs['env']['KT_ACTOR'], 'cointos-health')
            with self.assertRaises(ValueError):
                health_sidecar.reply_diagnostic('hello', 'missing', Path(tmp))

    def test_configured_model_can_precede_discovery_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'controller.json').write_text(json.dumps({'config': {'backends': {
                'opencode-go/deepseek-v4.1-flash': {'mode': 'opencode', 'location': 'hosted', 'provider': 'opencode-go'}
            }}}))
            with patch.object(health_sidecar, '_CFG', {}):
                models = health_sidecar.diagnostic_candidates({}, 'opencode/gemini-4-neon', root / 'state.sqlite3')
                self.assertEqual(models[0], 'opencode/gemini-4-neon')
            with patch.object(health_sidecar, '_CFG', {'excluded_providers': ['opencode']}):
                models = health_sidecar.diagnostic_candidates({}, 'opencode/gemini-4-neon', root / 'state.sqlite3')
                self.assertEqual(models, ['opencode-go/deepseek-v4.1-flash'])

    def test_approved_inactive_service_records_without_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            self.window.return_value = {'targets': ['inference'], 'reason': 'decode tests'}
            with patch.object(health_sidecar.subprocess, 'run') as state, \
                 patch.object(sidecar, '_launch_neon') as launch:
                state.return_value.stdout = 'inactive'
                event = sidecar.emit('service.unresponsive', 'local-inference', 'critical', 'down', {})
                self.assertEqual(event['maintenance']['reason'], 'decode tests')
                self.assertEqual(json.loads(sidecar.events_log.read_text()), event)
                launch.assert_not_called()
                for event_type, target, unit_state in [
                    ('service.unresponsive', 'cointos', 'inactive'),
                    ('service.unresponsive', 'local-inference', 'active'),
                    ('service.unresponsive', 'local-inference', 'failed'),
                    ('service.wedged', 'local-inference', 'inactive'),
                ]:
                    state.return_value.stdout = unit_state
                    event = sidecar.emit(event_type, target, 'critical', 'unexpected', {})
                    self.assertNotIn('maintenance', event)
                self.assertEqual(launch.call_count, 4)

    def test_approved_window_covers_retryable_transport_inference_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            self.window.return_value = {'targets': ['scheduler'], 'reason': 'kernel tests'}
            with patch.object(sidecar, '_launch_neon') as launch:
                event = sidecar.emit(
                    'inference.failure', 'event_test', 'high',
                    'Native execution needs recovery (native.error, inference_error)',
                    {'kind': 'native.error', 'reason': 'inference_error', 'backend': 'go'})
                self.assertEqual(event['maintenance']['reason'], 'kernel tests')
                self.assertEqual(json.loads(sidecar.events_log.read_text()), event)
                launch.assert_not_called()
                self.window.return_value = {'targets': ['inference'], 'reason': 'engine restart'}
                event = sidecar.emit(
                    'inference.failure', 'event_restart', 'high',
                    'Native execution needs recovery (inference.error, inference_error)',
                    {'kind': 'inference.error', 'reason': 'inference_error'})
                self.assertEqual(event['maintenance']['reason'], 'engine restart')
                launch.assert_not_called()
                for targets, reason in [(['cointos'], 'inference_error'),
                                        (['scheduler'], 'context_limit')]:
                    self.window.return_value = {'targets': targets, 'reason': 'unrelated'}
                    event = sidecar.emit(
                        'inference.failure', f'event_{reason}', 'high', 'unexpected',
                        {'kind': 'native.error', 'reason': reason})
                    self.assertNotIn('maintenance', event)
                self.assertEqual(launch.call_count, 2)

    def test_scheduler_window_covers_control_plane_stopped_by_partof(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            self.window.return_value = {'targets': ['scheduler'], 'reason': 'kernel tests'}
            with patch.object(sidecar, '_launch_neon') as launch, \
                 patch.object(health_sidecar.subprocess, 'run') as state:
                state.return_value.stdout = 'inactive'
                # cointos@%i has PartOf=cointos-scheduler@%i: a scheduler stop
                # stops the port-4222 control plane too.
                self.assertEqual(
                    sidecar.maintenance_window('service.unresponsive', 'cointos'),
                    {'targets': ['scheduler'], 'reason': 'kernel tests'})
                event = sidecar.emit('service.unresponsive', 'cointos', 'critical', 'down', {})
                self.assertEqual(event['maintenance']['reason'], 'kernel tests')
                launch.assert_not_called()
                self.window.return_value = {'targets': ['inference'], 'reason': 'decode tests'}
                self.assertIsNone(sidecar.maintenance_window('service.unresponsive', 'cointos'))

    def test_approved_window_resets_unresponsive_clock_during_restore_ramp(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                scheduler_config=Path(tmp) / 'missing-scheduler.json',
                cointos_config=Path(tmp) / 'missing-cointos.json',
                cooldown_seconds=0.0,
                unresponsive_seconds=60.0,
                dry_run=True,
            )
            self.window.return_value = {'targets': ['cointos'], 'reason': 'decode tests'}
            sidecar._unresponsive_since['cointos'] = time.time() - 255

            def _fake_probe(url, token=None, timeout=5.0):
                if url.endswith('/identities'):
                    return False, '<urlopen error [Errno 111] Connection refused>'
                return True, 'HTTP 200'

            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(sidecar, '_launch_neon') as launch, \
                 patch.object(health_sidecar, 'probe_http', side_effect=_fake_probe), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])), \
                 patch.object(health_sidecar.subprocess, 'run') as systemctl:
                emitted = sidecar.run_probes()
                # The active unit still fails the probe, but the window covers it:
                # no critical alert from downtime accumulated inside the window.
                self.assertEqual(emitted, [])
                self.assertGreater(sidecar._unresponsive_since['cointos'], time.time() - 10)
                launch.assert_not_called()
                systemctl.assert_not_called()

    def test_approved_window_suppresses_push_lag_and_restarts_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            self.window.return_value = {'targets': ['cointos'], 'reason': 'decode tests'}
            state = {
                'behind': 29,
                'cursor_after': 4,
                'latest_seq': 33,
                'oldest_unprocessed_at': time.time() - 197,
                'context_exhausted': None,
            }
            with patch.object(health_sidecar, 'check_push_lag', return_value=state):
                self.assertIsNone(sidecar.check_push_lag_now())
                self.assertIsNone(sidecar._push_lag_since)
                self.assertIsNone(sidecar._push_exhausted_since)

    def test_approved_window_suppresses_stuck_deliveries_and_restarts_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                scheduler_config=Path(tmp) / 'missing-scheduler.json',
                cointos_config=Path(tmp) / 'missing-cointos.json',
                cooldown_seconds=0.0,
                dry_run=True,
            )
            row = {'id': 'delivery_1', 'event': 'evt_1', 'target': '__interactive__',
                   'status': 'pending', 'error': '<urlopen error [Errno 111] Connection refused>'}
            sidecar._stuck_delivery_since['delivery_1'] = time.time() - 600
            self.window.return_value = {'targets': ['scheduler'], 'reason': 'kernel tests'}
            with patch.object(sidecar, '_launch_neon') as launch, \
                 patch.object(health_sidecar, 'probe_http', return_value=(True, 'HTTP 200')), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[row]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])):
                # A runtime outage inside the approved window queues delivery retries;
                # the accumulated clock is discarded instead of alerting mid-window.
                self.assertEqual(sidecar.run_probes(), [])
                self.assertEqual(sidecar._stuck_delivery_since, {})
                launch.assert_not_called()
                # Once the window ends the same row starts a fresh 3-minute clock,
                # so the pre-window backlog cannot alert immediately.
                self.window.return_value = None
                self.assertEqual(sidecar.run_probes(), [])
                self.assertGreater(sidecar._stuck_delivery_since['delivery_1'], time.time() - 10)
                launch.assert_not_called()

    def setUp(self):
        windows = patch('cointos.health_guardian.read_window', return_value=None)
        self.window = windows.start()
        self.addCleanup(windows.stop)
        # Unit tests must never consult the operator's live responders.
        self.real_scope_listing = health_sidecar._list_diag_scopes
        patcher = patch.object(health_sidecar, '_list_diag_scopes', return_value=set())
        self.scope_listing = patcher.start()
        self.addCleanup(patcher.stop)
        mirror = patch.object(health_sidecar.HealthSidecar, '_mirror_to_cointos')
        mirror.start()
        self.addCleanup(mirror.stop)
        # Probe runs must not scan the operator's live /proc for process start times.
        self.real_find_process_started_at = health_sidecar.find_process_started_at
        self.real_find_scheduler_started_at = health_sidecar.find_scheduler_started_at
        for name in ('find_process_started_at', 'find_scheduler_started_at'):
            started = patch.object(health_sidecar, name, return_value=None)
            started.start()
            self.addCleanup(started.stop)
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        directory = patch.object(health_sidecar, 'DEFAULT_STATE_DIR', Path(state.name))
        directory.start()
        self.addCleanup(directory.stop)
        depth = patch.dict('os.environ', {'COINTOS_HEALTH_DIAGNOSTIC_DEPTH': '0'})
        depth.start()
        self.addCleanup(depth.stop)
        for name in ('DEFAULT_EVENTS_DB', 'DEFAULT_RUNTIME_DB'):
            database = patch.object(health_sidecar, name, Path(state.name) / name)
            database.start()
            self.addCleanup(database.stop)

    def test_diagnostic_allows_one_escalation_and_blocks_recursion(self):
        for depth in ('0', '1', '2', '-1', 'invalid'):
            with self.subTest(depth=depth), \
                 patch.dict('os.environ', {'COINTOS_HEALTH_DIAGNOSTIC_DEPTH': depth}), \
                 patch.object(health_sidecar, '_run_routed_diagnostic', return_value=0) as route:
                result = health_sidecar.run_diagnostic({'type': 'memory.pressure', 'target': 'host'}, 'repair')
                if depth in ('0', '1'):
                    self.assertEqual(result, 0)
                    self.assertEqual(route.call_args.args[3]['COINTOS_HEALTH_DIAGNOSTIC_DEPTH'],
                                     str(int(depth) + 1))
                    if depth == '1':
                        self.assertIn('Do not launch another diagnostic', route.call_args.args[1])
                else:
                    self.assertEqual(result, 1)
                    route.assert_not_called()

    def test_diagnostic_coalesces_same_incident_across_event_ids(self):
        event = dict(id='first', type='memory.pressure', target='host')
        def run(*args):
            with patch.object(health_sidecar, '_run_routed_diagnostic') as duplicate:
                self.assertEqual(health_sidecar.run_diagnostic(dict(event, id='next'), 'repair'), 0)
                duplicate.assert_not_called()
                # The one permitted escalation has a separate admission slot.
                with patch.dict('os.environ', {'COINTOS_HEALTH_DIAGNOSTIC_DEPTH': '1'}):
                    duplicate.return_value = 0
                    self.assertEqual(health_sidecar.run_diagnostic(event, 'escalate'), 0)
                    duplicate.assert_called_once()
            return 1
        with patch.object(health_sidecar, '_run_routed_diagnostic', side_effect=run) as route:
            self.assertEqual(health_sidecar.run_diagnostic(event, 'repair'), 1)
            self.assertEqual(route.call_count, 1)
        # Failure releases admission; lock files themselves are retained.
        with patch.object(health_sidecar, '_run_routed_diagnostic', return_value=0) as route:
            self.assertEqual(health_sidecar.run_diagnostic(event, 'retry'), 0)
            route.assert_called_once()

    def test_restart_adopts_legacy_scopes_and_rebound_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            first = health_sidecar.HealthSidecar(state_dir=state_dir, global_spawn_cooldown_seconds=0)
            event = dict(id='health_before_restart', type='inference.model_reloaded',
                         target='halogen', severity='critical', summary='reloaded', details={})
            proc = type('P', (), {'pid': 42, 'poll': lambda self: None})()
            with patch.object(first, '_mirror_to_cointos'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=proc), \
                 patch.object(health_sidecar, 'build_diag_command',
                              side_effect=lambda ev, prompt: ['run', f'--unit={health_sidecar._diag_scope_unit(ev)}']):
                # emit writes the durable event before launching.
                with patch.object(health_sidecar.time, 'time', return_value=1000):
                    first.emit(event['type'], event['target'], event['severity'], event['summary'], {})
                launched_event = json.loads(first.events_log.read_text().splitlines()[0])
                unit = health_sidecar._diag_scope_unit(launched_event)
            self.scope_listing.return_value = {unit}
            restarted = health_sidecar.HealthSidecar(state_dir=state_dir, global_spawn_cooldown_seconds=0)
            self.assertEqual(restarted._adopted_scopes[unit],
                             ('inference.model_reloaded:halogen', 'critical'))
            with patch.object(health_sidecar.subprocess, 'Popen', return_value=proc) as spawn, \
                 patch.object(health_sidecar, '_stop_diag_scope') as stop:
                self.assertFalse(restarted._launch_neon('inference.model_reloaded:halogen', event))
                spawn.assert_not_called()
                stop.assert_not_called()
                # Only disappearance from systemd releases dedupe and capacity.
                self.scope_listing.return_value = set()
                self.assertTrue(restarted._launch_neon('inference.model_reloaded:halogen', event))
                self.assertEqual(spawn.call_count, 1)
                stop.assert_not_called()

    def test_restart_counts_every_survivor_including_duplicate_keys(self):
        for severities in (['high', 'high'], ['high', 'critical'], ['high'] * 5):
            with self.subTest(severities=severities), tempfile.TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                events = [
                    dict(id=f'health_{i}', type='memory.high', target='host-swap', severity=severity)
                    for i, severity in enumerate(severities)
                ]
                (state_dir / 'events.jsonl').write_text(
                    '\n'.join(json.dumps(event) for event in events) + '\n{broken\n')
                self.scope_listing.return_value = {health_sidecar._diag_scope_unit(event) for event in events}
                sidecar = health_sidecar.HealthSidecar(state_dir=state_dir, global_spawn_cooldown_seconds=0)
                self.assertEqual(len(sidecar._adopted_scopes), len(events))
                event = dict(id='health_new', type='service.down', target='other',
                             severity='high', summary='down', details={})
                proc = type('P', (), {'pid': 42, 'poll': lambda self: None})()
                with patch.object(health_sidecar.subprocess, 'Popen', return_value=proc) as spawn, \
                     patch.object(health_sidecar, '_stop_diag_scope') as stop:
                    self.assertFalse(sidecar._launch_neon('service.down:other', event))
                    event['severity'] = 'critical'
                    allowed = severities == ['high', 'high']
                    self.assertEqual(sidecar._launch_neon('service.down:other', event), allowed)
                    # A second critical cannot exceed the single emergency slot.
                    self.assertFalse(sidecar._launch_neon('service.down:another', event))
                    self.assertEqual(spawn.call_count, int(allowed))
                    stop.assert_not_called()

    def test_scope_enumeration_failure_and_unknown_identity_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = 'cointos-health-diag-unknown.scope'
            self.scope_listing.return_value = {unit}
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp))
            event = dict(id='new', type='service.down', target='other',
                         severity='critical', summary='down', details={})
            with patch.object(health_sidecar.subprocess, 'Popen') as spawn, \
                 patch.object(health_sidecar, '_stop_diag_scope') as stop:
                self.assertFalse(sidecar._launch_neon('service.down:other', event))
                self.scope_listing.return_value = None
                self.assertFalse(sidecar._launch_neon('service.down:other', event))
                self.assertIn(unit, sidecar._adopted_scopes)
                spawn.assert_not_called()
                stop.assert_not_called()

    def test_list_diag_scopes_includes_deactivating_but_not_dead_units(self):
        # Exercise the real helper rather than the per-test isolation mock.
        with patch.object(health_sidecar.shutil, 'which', return_value='/usr/bin/systemctl'), \
             patch.dict('os.environ', {'XDG_RUNTIME_DIR': '/run/user/test'}), \
             patch.object(health_sidecar.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '\n'.join(
                f'cointos-health-diag-{state}.scope loaded {state} running description'
                for state in ('active', 'activating', 'deactivating', 'inactive', 'failed')
            )
            # The original function is saved before patching in setUp.
            self.assertEqual(self.real_scope_listing(), {
                f'cointos-health-diag-{state}.scope'
                for state in ('active', 'activating', 'deactivating')
            })
            run.return_value.returncode = 1
            self.assertIsNone(self.real_scope_listing())
            run.side_effect = health_sidecar.subprocess.TimeoutExpired('systemctl', 5)
            self.assertIsNone(self.real_scope_listing())

    def test_kv_cache_miss_detection_and_watermark(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'm1', json.dumps({
                    'location': 'local', 'backend': 'local_alpha',
                    'instance': 'inst1', 'prompt_tokens': 50000, 'cached_tokens': 49500,
                    'cache_reuse_ratio': 0.99, 'recorded_at': 1000.0,
                })),
            )
            conn.commit()
            # Cold baseline captures watermark without alerting on history
            wm, misses = health_sidecar.check_kv_cache_misses(db_path, 0)
            self.assertEqual(wm, 1)
            self.assertEqual(misses, [])

            # Insert a huge warm-episode KV-cache miss (52k prompt following 50k within 60s, 10% reuse)
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'm2', json.dumps({
                    'location': 'local', 'backend': 'local_alpha',
                    'instance': 'inst1', 'prompt_tokens': 52000, 'cached_tokens': 5200,
                    'cache_reuse_ratio': 0.10, 'recorded_at': 1060.0,
                })),
            )
            conn.commit()
            conn.close()

            wm2, misses2 = health_sidecar.check_kv_cache_misses(db_path, wm)
            self.assertEqual(wm2, 2)
            self.assertEqual(len(misses2), 1)
            self.assertEqual(misses2[0]['uncached_tokens'], 46800)

    def test_kv_cache_miss_distinguishes_prompt_growth_from_prefix_loss(self):
        for cached, expected in ((18915, False), (18908, False),
                                 (10724, False), (10723, True), (0, True)):
            with self.subTest(cached=cached), tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / 'state.sqlite3'
                with sqlite3.connect(db_path) as conn:
                    conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
                    base = {'location': 'local', 'backend': 'local', 'instance': 'inst1',
                            'cache_identity': 'same-client'}
                    conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                                 ('metrics', 'previous', json.dumps({
                                     **base, 'prompt_tokens': 18915, 'cached_tokens': 18000,
                                     'cache_reuse_ratio': 18000 / 18915, 'recorded_at': 1000.0,
                                 })))
                wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)
                with sqlite3.connect(db_path) as conn:
                    conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                                 ('metrics', 'growth', json.dumps({
                                     **base, 'prompt_tokens': 44336, 'cached_tokens': cached,
                                     'cache_reuse_ratio': cached / 44336,
                                     'recorded_at': 1060.0, 'wall_seconds': 59.9,
                                 })))
                new_wm, misses = health_sidecar.check_kv_cache_misses(db_path, wm)
                self.assertEqual(new_wm, 2)
                self.assertEqual([m['metric_id'] for m in misses],
                                 ['growth'] if expected else [])

    def test_kv_cache_miss_classifies_small_shrink_without_suppressing_alert(self):
        for prompt, classification, shrink in (
            (85626, 'prompt_shrink_prefix_change_possible', 6589),
            (92215, 'cause_unknown', 0),
            (93000, 'cause_unknown', 0),
        ):
            with self.subTest(prompt=prompt), tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / 'state.sqlite3'
                base = {'location': 'local', 'backend': 'local', 'instance': 'inst1',
                        'cache_identity': 'same-client'}
                with sqlite3.connect(db_path) as conn:
                    conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
                    conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                                 ('metrics', 'previous-exact', json.dumps({
                                     **base, 'prompt_tokens': 92215, 'cached_tokens': 91640,
                                     'cache_reuse_ratio': 91640 / 92215,
                                     'recorded_at': 1796544900.1500378,
                                 })))
                wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)
                with sqlite3.connect(db_path) as conn:
                    conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                                 ('metrics', 'affected-exact', json.dumps({
                                     **base, 'prompt_tokens': prompt, 'cached_tokens': 24576,
                                     'cache_reuse_ratio': 24576 / prompt,
                                     'recorded_at': 1796544986.7208767,
                                     'wall_seconds': 86.51421117782593,
                                 })))
                new_wm, misses = health_sidecar.check_kv_cache_misses(db_path, wm)
                self.assertEqual(new_wm, 2)
                self.assertEqual(len(misses), 1)
                miss = misses[0]
                self.assertEqual(miss['metric_id'], 'affected-exact')
                self.assertEqual(miss['previous_metric_id'], 'previous-exact')
                self.assertEqual(miss['idle_seconds'], 0.1)
                self.assertEqual(miss['prompt_shrink_tokens'], shrink)
                self.assertEqual(miss['missing_prefix_tokens'], min(prompt, 92215) - 24576)
                self.assertEqual(miss['prefix_loss_classification'], classification)
                self.assertEqual(health_sidecar.check_kv_cache_misses(db_path, new_wm),
                                 (new_wm, []))

    def test_kv_cache_miss_skips_expected_cold_starts_and_compaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'base', json.dumps({
                    'location': 'local', 'backend': 'local_beta',
                    'instance': 'pers1', 'prompt_tokens': 36000, 'cached_tokens': 35900,
                    'cache_reuse_ratio': 0.997, 'recorded_at': 1000.0,
                })),
            )
            conn.commit()
            wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)

            # 1. Brand-new instance first turn (cold start) -> ignored
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'new_inst', json.dumps({
                    'location': 'local', 'backend': 'local_alpha',
                    'instance': 'ephem_new', 'prompt_tokens': 25000, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'recorded_at': 1050.0,
                })),
            )
            # 2. Idle cold episode after >900s -> ignored
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'idle_cold', json.dumps({
                    'location': 'local', 'backend': 'local_beta',
                    'instance': 'pers1', 'prompt_tokens': 38000, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'recorded_at': 9600.0,
                })),
            )
            # 3. Post-compaction prompt shrink (>10% smaller within 60s) -> ignored
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'compacted', json.dumps({
                    'location': 'local', 'backend': 'local_beta',
                    'instance': 'pers1', 'prompt_tokens': 20000, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'recorded_at': 9660.0,
                })),
            )
            # 4. Genuine warm-episode cache miss (growing prompt within 60s) -> alerted
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'real_miss', json.dumps({
                    'location': 'local', 'backend': 'local_beta',
                    'instance': 'pers1', 'prompt_tokens': 22000, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'recorded_at': 9720.0,
                })),
            )
            conn.commit()
            conn.close()

            wm2, misses = health_sidecar.check_kv_cache_misses(db_path, wm)
            self.assertEqual(wm2, 5)
            self.assertEqual([m['metric_id'] for m in misses], ['real_miss'])
            self.assertEqual(misses[0]['prev_prompt_tokens'], 20000)
            self.assertEqual(misses[0]['idle_seconds'], 60.0)

    def test_kv_cache_miss_slow_turn_reports_true_idle_time(self):
        """A slow turn's own duration is not idle time between turns."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'prev', json.dumps({
                    'location': 'local', 'backend': 'local_gamma',
                    'instance': 'pers2', 'prompt_tokens': 54000, 'cached_tokens': 53700,
                    'cache_reuse_ratio': 0.994, 'recorded_at': 1000.0,
                })),
            )
            conn.commit()
            wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)

            # This turn started 2s after the previous one ended but took 1200s, so both
            # turns' recorded_at timestamps are 1202s apart. It must still alert.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('metrics', 'slow_miss', json.dumps({
                    'location': 'local', 'backend': 'local_gamma',
                    'instance': 'pers2', 'prompt_tokens': 57000, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'wall_seconds': 1200.0,
                    'native_prefill_tokens': 60000, 'recorded_at': 2202.0,
                })),
            )
            conn.commit()
            conn.close()

            _, misses = health_sidecar.check_kv_cache_misses(db_path, wm)
            self.assertEqual([m['metric_id'] for m in misses], ['slow_miss'])
            self.assertEqual(misses[0]['idle_seconds'], 2.0)

    def test_kv_cache_miss_separates_clients_on_shared_external_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                         ('instances', 'shared', json.dumps({'driver': 'external'})))
            base = {'location': 'local', 'backend': 'local', 'instance': 'shared',
                    'prompt_tokens': 18963, 'cached_tokens': 0,
                    'cache_reuse_ratio': 0.0, 'recorded_at': 1000.0}
            def insert(ident, **fields):
                conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                             ('metrics', ident, json.dumps({**base, **fields})))
                conn.commit()
            insert('legacy_probe', prompt_tokens=487)
            wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)
            insert('ambiguous_legacy')
            insert('client_a_first', cache_identity='hash-a')
            insert('client_b_first', cache_identity='hash-b', prompt_tokens=40000)
            insert('client_a_next', cache_identity='hash-a', prompt_tokens=20000,
                   recorded_at=1060.0)
            insert('changed_backend', cache_identity='hash-a', backend='other')
            _, misses = health_sidecar.check_kv_cache_misses(db_path, wm)
            self.assertEqual([m['metric_id'] for m in misses], ['client_a_next'])
            self.assertEqual(misses[0]['prev_prompt_tokens'], 18963)
            self.assertEqual(misses[0]['cache_identity'], 'hash-a')
            conn.close()

    def test_kv_cache_miss_skips_first_turn_after_engine_restart_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            base = {
                'location': 'local', 'backend': 'local_cointelprofessional',
                'instance': 'pers1', 'cache_identity': 'cid-1',
            }
            def insert(ident, **fields):
                conn.execute('INSERT INTO records VALUES (?, ?, ?)',
                             ('metrics', ident, json.dumps({**base, **fields})))
                conn.commit()

            # Pre-restart turn completed at t=1000
            insert('pre_base', prompt_tokens=79653, cached_tokens=79000,
                   cache_reuse_ratio=0.992, recorded_at=1000.0)
            wm, _ = health_sidecar.check_kv_cache_misses(db_path, 0)

            # A genuine miss BEFORE a subsequent restart at t=1300 must still alert
            insert('pre_real_miss', prompt_tokens=80000, cached_tokens=0,
                   cache_reuse_ratio=0.0, recorded_at=1100.0)

            # Engine restarts at t=1300. First post-restart turn is superseded with null prompt_tokens,
            # followed by the first completed turn at t=1550 reusing 16382 of 81129 tokens -> expected cold prefill
            insert('post_superseded', prompt_tokens=None, cached_tokens=None,
                   cache_reuse_ratio=None, wall_seconds=10.9, recorded_at=1500.0)
            insert('post_first', prompt_tokens=81129, cached_tokens=16382,
                   cache_reuse_ratio=0.2019, wall_seconds=49.9, recorded_at=1550.0)

            # A miss on the SECOND completed turn after restart must still alert
            insert('post_second_miss', prompt_tokens=81800, cached_tokens=0,
                   cache_reuse_ratio=0.0, wall_seconds=45.0, recorded_at=1620.0)
            conn.close()

            _, misses = health_sidecar.check_kv_cache_misses(db_path, wm, engine_started_at=1300.0)
            self.assertEqual([m['metric_id'] for m in misses], ['pre_real_miss', 'post_second_miss'])

    def test_find_process_started_at_matches_exact_engine_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp)
            (proc_root / 'stat').write_text('cpu 0 0 0 0\nbtime 1000000\n', encoding='utf-8')

            def add_proc(pid: int, comm: str, cmdline: bytes, start_ticks: int) -> None:
                pdir = proc_root / str(pid)
                pdir.mkdir()
                (pdir / 'comm').write_text(comm + '\n', encoding='utf-8')
                (pdir / 'cmdline').write_bytes(cmdline)
                # fields after ") ": 19 dummy fields (state..num_threads) then starttime at index 19
                fields = ['S'] + ['0'] * 18 + [str(start_ticks), '0']
                (pdir / 'stat').write_text(f"{pid} ({comm}) {' '.join(fields)}\n", encoding='utf-8')

            add_proc(101, 'flash_serve', b'/usr/local/bin/flash_serve\x00--port\x008730\x00', 5000)
            # Shell command mentioning flash_serve must NOT match
            add_proc(202, 'bash', b'/bin/bash\x00-c\x00grep flash_serve\x00', 9000)
            add_proc(303, 'llama-server', b'/opt/llama-server\x00--port\x008732\x00', 7500)

            with patch.object(health_sidecar.os, 'sysconf', return_value=100):
                self.assertEqual(
                    self.real_find_process_started_at(('flash_serve',), proc_root=proc_root),
                    1000050.0,
                )
                self.assertEqual(
                    self.real_find_process_started_at(('llama-server', 'flash_serve'), proc_root=proc_root),
                    1000075.0,
                )
                self.assertIsNone(
                    self.real_find_process_started_at(('nonexistent',), proc_root=proc_root),
                )

    def test_check_kv_misses_now_passes_engine_started_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            with patch.object(
                health_sidecar, 'resolve_local_inference_probe',
                return_value=('halogen', 'http://127.0.0.1:8731/health', ('flash_serve',), True),
            ), patch.object(
                health_sidecar, 'find_process_started_at', return_value=12345.0,
            ) as started_mock, patch.object(
                health_sidecar, 'check_kv_cache_misses', return_value=(7, []),
            ) as check_mock:
                self.assertEqual(sidecar.check_kv_misses_now(), [])
            started_mock.assert_called_once_with(('flash_serve',))
            check_mock.assert_called_once_with(sidecar.runtime_db, 0, engine_started_at=12345.0)

    def test_kv_miss_wake_requires_more_than_300_seconds_to_first_output(self):
        for seconds in (20.0, 31.0, 299.9, 300.0, None, 'slow', float('nan'), float('inf')):
            with self.subTest(seconds=seconds), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sidecar = health_sidecar.HealthSidecar(state_dir=root)
                miss = {'first_output_seconds': seconds, 'uncached_tokens': 80000}
                with patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(7, [miss])), \
                     patch.object(sidecar, '_mirror_to_cointos') as mirror, \
                     patch.object(sidecar, '_launch_neon') as launch:
                    self.assertEqual(sidecar.check_kv_misses_now(), [])
                    mirror.assert_not_called()
                    launch.assert_not_called()
                self.assertEqual(sidecar._state['metrics_rowid'], 7)
                restarted = health_sidecar.HealthSidecar(state_dir=root)
                self.assertEqual(restarted._state['metrics_rowid'], 7)

    def test_kv_miss_wake_selects_only_slow_misses_from_mixed_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp))
            brief = {'first_output_seconds': 20.0, 'uncached_tokens': 90000}
            slow = {'first_output_seconds': 300.1, 'uncached_tokens': 40000,
                    'prompt_tokens': 50000, 'cache_reuse_ratio': 0.2, 'backend': 'local'}
            with patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(8, [brief, slow])), \
                 patch.object(sidecar, '_mirror_to_cointos') as mirror, \
                 patch.object(sidecar, '_launch_neon', return_value=True) as launch:
                events = sidecar.check_kv_misses_now()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['details'], {'worst': slow, 'count': 1})
            self.assertIn('300.1s to first output', events[0]['summary'])
            mirror.assert_called_once_with(events[0])
            launch.assert_called_once_with('inference.kv_cache_miss:local', events[0])

    def test_emit_writes_durable_jsonl_and_enforces_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=600.0, dry_run=True)
            with patch.object(sidecar, '_mirror_to_cointos'):
                ev1 = sidecar.emit('pipeline.delivery_stuck', 'worker-a', 'high', 'down 65s', {'elapsed_seconds': 65})
                self.assertIsNotNone(ev1)
                # Second emit within cooldown is suppressed for a non-critical alert
                ev2 = sidecar.emit('pipeline.delivery_stuck', 'worker-a', 'high', 'down 95s', {'elapsed_seconds': 95})
                self.assertIsNone(ev2)
            lines = (Path(tmp) / 'events.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])['type'], 'pipeline.delivery_stuck')

    def test_journal_patterns_match_model_reload_and_compaction_storm(self):
        lines = [
            ('inference.model_reloaded', 'Nov 30 18:00:51 host1 podman: container died abc (name=cointos-inference-halogen)'),
            ('inference.model_reloaded', 'Dec 04 14:53:29 host1 podman[4156494]: 2026-12-04 14:53:29 +1100 AEDT container died 7eeda553 (image=ghcr.io/peonist-ai/halogen-flash-server@sha256:3041, name=agent-inference-halogen, org.opencontainers.image.title=halogen-flash-server)'),
            ('inference.compaction_storm', 'Nov 30 17:57:06 host1 cointos-inference-halogen: halogen: the engine has not answered PING for 45s: compact_stall +2799'),
            ('inference.engine_wedge', 'Dec 02 22:50:56 host1 agent-inference-halogen[216669]: halogen: the engine has not answered PING for 45s (engine state R, no compaction in progress)'),
        ]
        for expected_type, sample in lines:
            matched = health_sidecar.match_journal_line(sample)
            self.assertIsNotNone(matched, sample)
            self.assertEqual(matched[0], expected_type, sample)
        # A real engine line still alerts after the message anchor.
        real_engine = (
            'Dec 05 06:12:47 halomit agent-inference-halogen[1923903]: '
            'halogen: engine listening after 6s'
        )
        self.assertEqual(
            health_sidecar.match_journal_line(real_engine)[0],
            'inference.model_reloaded',
        )
        # Kernel OOM evidence still belongs to the compaction-storm rule.
        kernel_oom = 'Dec 05 14:00:00 halomit kernel: Out of memory: Killed process 123 (flash_serve)'
        self.assertEqual(
            health_sidecar.match_journal_line(kernel_oom)[0],
            'inference.compaction_storm',
        )
        ephemeral_helper = (
            'Dec 04 15:46:06 halomit podman[77942]: 2026-12-04 15:46:06.55844452 +1100 AEDT '
            'm=+0.189401753 container died 9f23509b (image=ghcr.io/peonist-ai/halogen-flash-server@sha256:3041, '
            'name=thirsty_diffie, org.opencontainers.image.title=halogen-flash-server)'
        )
        self.assertIsNone(health_sidecar.match_journal_line(ephemeral_helper))
        # `podman run --rm --entrypoint cat` helpers dump the image's shell
        # entrypoint to the journal under a random container name. Its source
        # text contains every engine phrase and must not raise alerts.
        entrypoint_dump = [
            'Dec 05 14:11:45 halomit intelligent_fermi[2690299]:       '
            'echo "halogen: engine listening after ${t}s"',
            'Dec 05 14:11:45 halomit intelligent_fermi[2690299]:     '
            'echo "halogen: stop requested; engine exited (rc=$RC)" >&2',
            'Dec 05 14:11:45 halomit intelligent_fermi[2690299]:         '
            'echo "halogen: the engine has not answered PING for ${deferred}s: '
            'the kernel is compacting host memory (compact_stall +$(( cs_now - cs_prev )) '
            'since the last probe). Not counted as a wedge yet" >&2',
        ]
        for sample in entrypoint_dump:
            self.assertIsNone(health_sidecar.match_journal_line(sample), sample)

    def test_resolve_local_inference_probe_tracks_gufo_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scheduler = root / 'cointel.json'
            cointos = root / 'cointos.json'
            scheduler.write_text(json.dumps({
                'default_backend': 'local',
                'backends': {
                    'local': {
                        'location': 'local',
                        'mode': 'request',
                        'model': 'Qwen3.8-Flash-Next-Gufo-Custom',
                        'url': 'http://127.0.0.1:8731/v1',
                    },
                },
            }), encoding='utf-8')
            cointos.write_text('{}', encoding='utf-8')
            target, url, procs, is_halogen = health_sidecar.resolve_local_inference_probe(
                scheduler, cointos,
            )
        self.assertEqual(target, 'local-inference')
        self.assertTrue(url.endswith('/health'), url)
        self.assertIn('gufo', procs)
        self.assertFalse(is_halogen)

    def test_host_swap_alert_requires_ram_pressure_or_near_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=0.0, dry_run=True)
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])):
                # 1. Cold swap (85% full) with 85 GiB RAM available -> benign, no alert
                with patch.object(health_sidecar, 'read_meminfo', return_value={
                    'SwapTotal': 8 * 1024 * 1024,
                    'SwapFree': int(1.2 * 1024 * 1024),
                    'MemAvailable': 85 * 1024 * 1024,
                }):
                    self.assertEqual(sidecar.run_probes(), [])

                # 2. Parked swap at the post-cutover baseline (82% full, 15 GiB
                #    MemAvailable, which the served engine leaves in normal operation)
                #    -> benign, no alert. A 32 GiB gate made this band permanently true.
                with patch.object(health_sidecar, 'read_meminfo', return_value={
                    'SwapTotal': 8 * 1024 * 1024,
                    'SwapFree': int(1.44 * 1024 * 1024),
                    'MemAvailable': int(14.8 * 1024 * 1024),
                }):
                    self.assertEqual(sidecar.run_probes(), [])

                # 3. Swap 85% full with RAM at the critical floor (9 GiB available)
                #    -> swap pressure is real; both the RAM floor and the swap band report.
                with patch.object(health_sidecar, 'read_meminfo', return_value={
                    'SwapTotal': 8 * 1024 * 1024,
                    'SwapFree': int(1.2 * 1024 * 1024),
                    'MemAvailable': 9 * 1024 * 1024,
                }):
                    emitted = sidecar.run_probes()
                    self.assertEqual(
                        sorted(e['target'] for e in emitted), ['host-ram', 'host-swap'],
                    )
                    swap = next(e for e in emitted if e['target'] == 'host-swap')
                    self.assertEqual(swap['details']['mem_available_gib'], 9.0)

                # 4. Swap >= 95% full even with 85 GiB RAM available -> alerts
                with patch.object(health_sidecar, 'read_meminfo', return_value={
                    'SwapTotal': 8 * 1024 * 1024,
                    'SwapFree': int(0.3 * 1024 * 1024),
                    'MemAvailable': 85 * 1024 * 1024,
                }), patch.object(health_sidecar, 'read_pressure_vmstat', return_value={
                    'pswpin': 10, 'pswpout': 20, 'oom_kill': 0,
                }):
                    emitted = sidecar.run_probes()
                    self.assertEqual([e['target'] for e in emitted], ['host-swap'])
                    self.assertEqual(emitted[0]['details']['pswpin'], 10)
                    self.assertEqual(emitted[0]['details']['pswpout'], 20)
                    self.assertEqual(emitted[0]['details']['oom_kill'], 0)

    def test_host_swap_diagnostic_policy_requires_attribution_and_benign_silence(self):
        policy = health_sidecar.HEALTH_REPAIR_POLICY
        self.assertIn('pswpin', policy)
        self.assertIn('VmSwap', policy)
        self.assertIn('cold parked swap pages', policy)
        self.assertIn('stay silent', policy)
        self.assertIn('not an immediate-restart emergency', policy)
        self.assertIn('coordinate with active runtime/measurement owners', policy)
        self.assertIn('maintenance mechanism', policy)
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=0.0, dry_run=False)
            captured = {}
            def fake_build(event, prompt):
                captured['prompt'] = prompt
                return ['/bin/true']
            fake_proc = type('FakeProc', (), {'pid': 12345, 'poll': lambda self: None})()
            with patch.object(health_sidecar, 'build_diag_command', side_effect=fake_build), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=fake_proc):
                launched = sidecar._launch_neon('memory.high:host-swap', {
                    'id': 'health_swap_test',
                    'type': 'memory.high',
                    'target': 'host-swap',
                    'severity': 'high',
                    'summary': 'Host swap 99% full (15.9/16.0 GiB)',
                    'details': {'swap_pct': 99.6, 'mem_available_gib': 44.0, 'pswpin': 10, 'pswpout': 20, 'oom_kill': 0},
                })
            self.assertTrue(launched)
            prompt = captured['prompt']
            self.assertIn('pswpin', prompt)
            self.assertIn('VmSwap', prompt)
            self.assertIn('stay silent', prompt)
            self.assertIn('cold parked swap', prompt)

    def test_root_disk_headroom_alerts_before_the_filesystem_fills(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=0.0, dry_run=True)
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}):
                # 22 GiB free is above the 15 GiB floor -> no alert.
                with patch.object(health_sidecar, 'read_disk_usage', return_value={
                    'path': '/', 'total_gib': 1400.0, 'free_gib': 22.0, 'used_pct': 98.4,
                }):
                    self.assertEqual(sidecar.run_probes(), [])

                # 12 GiB free -> high.
                with patch.object(health_sidecar, 'read_disk_usage', return_value={
                    'path': '/', 'total_gib': 1400.0, 'free_gib': 12.0, 'used_pct': 99.1,
                }):
                    emitted = sidecar.run_probes()
                    self.assertEqual([e['target'] for e in emitted], ['host-disk'])
                    self.assertEqual(emitted[0]['type'], 'storage.high')
                    self.assertEqual(emitted[0]['severity'], 'high')
                    self.assertEqual(emitted[0]['details']['free_gib'], 12.0)

                # 4 GiB free -> critical, below the 6 GiB threshold.
                with patch.object(health_sidecar, 'read_disk_usage', return_value={
                    'path': '/', 'total_gib': 1400.0, 'free_gib': 4.0, 'used_pct': 99.7,
                }):
                    emitted = sidecar.run_probes()
                    self.assertEqual([e['target'] for e in emitted], ['host-disk'])
                    self.assertEqual(emitted[0]['severity'], 'critical')

    def test_build_diag_command_uses_transient_scope_when_available(self):
        event = {'id': 'health_abc123', 'type': 'memory.high'}
        with patch.object(health_sidecar.shutil, 'which', return_value='/usr/bin/systemd-run'), \
             patch.dict('os.environ', {'XDG_RUNTIME_DIR': '/run/user/1000'}, clear=False):
            cmd = health_sidecar.build_diag_command(event, 'diagnose this')
        self.assertEqual(cmd[:6], ['/usr/bin/systemd-run', '--user', '--scope', '--quiet', '--collect', '--unit=cointos-health-diag-health_abc123'])
        self.assertIn('MemoryHigh=8G', cmd)
        self.assertIn('MemoryMax=10G', cmd)
        self.assertIn('MemorySwapMax=512M', cmd)
        self.assertIn('RuntimeMaxSec=1800', cmd)
        self.assertIn('TimeoutStopSec=15', cmd)
        self.assertEqual(health_sidecar._extract_scope_unit(cmd), 'cointos-health-diag-health_abc123.scope')
        self.assertIn('--run-diagnostic',cmd)
        self.assertEqual(cmd[-2:], ['--diagnostic-prompt','diagnose this'])

        with patch.object(health_sidecar.shutil, 'which', return_value=None):
            fallback = health_sidecar.build_diag_command(event, 'diagnose this')
        self.assertEqual(fallback[:3], ['env', 'KT_ACTOR=cointos-health', health_sidecar.sys.executable])
        self.assertIn('--run-diagnostic',fallback)
        self.assertIsNone(health_sidecar._extract_scope_unit(fallback))

    def test_reap_agents_stops_transient_scope_on_exit(self):
        class FakeProc:
            def __init__(self, rc):
                self.returncode = rc

            def poll(self):
                return self.returncode

        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            sidecar._active_agents['k_done'] = FakeProc(0)
            sidecar._active_units['k_done'] = 'cointos-health-diag-health_done.scope'
            sidecar._active_agents['k_live'] = FakeProc(None)
            sidecar._active_units['k_live'] = 'cointos-health-diag-health_live.scope'
            with patch.object(health_sidecar, '_stop_diag_scope') as stop_mock:
                sidecar._reap_agents()
            stop_mock.assert_called_once_with('cointos-health-diag-health_done.scope')
            self.assertNotIn('k_done', sidecar._active_agents)
            self.assertNotIn('k_done', sidecar._active_units)
            self.assertIn('k_live', sidecar._active_agents)
            self.assertIn('k_live', sidecar._active_units)

    def test_spawn_agent_prompt_warns_against_unbounded_inference_fetchall(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=False)
            captured: dict = {}

            class FakeProc:
                pid = 4242

                def poll(self):
                    return None

            def fake_build(event, prompt):
                captured['prompt'] = prompt
                return ['echo', 'ok']

            event = {
                'id': 'health_test_sqlite',
                'type': 'inference.kv_cache_miss',
                'target': 'local',
                'severity': health_sidecar.SEVERITY_HIGH,
                'summary': 'KV cache miss',
                'details': {},
            }
            with patch.object(health_sidecar, 'build_diag_command', side_effect=fake_build), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=FakeProc()):
                spawned = sidecar._launch_neon('inference.kv_cache_miss:local', event)
            self.assertTrue(spawned)
            self.assertIn("kind='metrics'", captured['prompt'])
            self.assertIn("never fetchall() on kind='inference'", captured['prompt'])


    def test_hanging_requests_and_stuck_deliveries_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_old', json.dumps({'instance': 'inst1', 'state': 'running', 'started_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_fresh', json.dumps({'instance': 'inst2', 'state': 'running', 'started_at': 2500.0})),
            )
            conn.commit()
            conn.close()
            hanging = health_sidecar.check_hanging_requests(rt_db, max_age_seconds=900.0, now=2600.0)
            self.assertEqual(len(hanging), 1)
            self.assertEqual(hanging[0]['request_id'], 'req_old')

            ev_db = Path(tmp) / 'events.sqlite3'
            conn2 = sqlite3.connect(ev_db)
            conn2.execute('CREATE TABLE deliveries(id TEXT PRIMARY KEY, event TEXT, target TEXT, subscription TEXT, status TEXT, request TEXT, error TEXT)')
            conn2.execute("INSERT INTO deliveries VALUES ('d1', 'e1', 'alpha', 's1', 'pending', NULL, NULL)")
            conn2.execute("INSERT INTO deliveries VALUES ('d2', 'e2', 'alpha', 's1', 'accepted', NULL, NULL)")
            conn2.commit()
            conn2.close()
            stuck = health_sidecar.check_stuck_deliveries(ev_db)
            self.assertEqual(len(stuck), 1)
            self.assertEqual(stuck[0]['id'], 'd1')

    def test_hanging_requests_excludes_actively_streaming_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            # 1. Actively streaming output -> NOT hanging despite > 15 min total runtime
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_active_output', json.dumps({'instance': 'inst_out', 'state': 'running', 'admitted_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_out', 'output', '{}', 2595.0),
            )
            # 2. Inference-owned chunks that went silent >= 15 min ago -> IS hanging
            # (inserted in chronological seq order, matching store.emit's monotonic timestamps)
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_stalled_chunk', json.dumps({'instance': 'inst_chunk_stalled', 'state': 'running', 'created_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('inference', 'inf_chunk_stalled', json.dumps({'instance': 'inst_chunk_stalled', 'state': 'running'})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inf_chunk_stalled', 'chunk', '{}', 1500.0),
            )
            # 2b. Actively streaming chunks (owned by inference record, as in cointos_scheduler) -> NOT hanging
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_active_chunk', json.dumps({'instance': 'inst_chunk', 'state': 'running', 'created_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('inference', 'inf_chunk_active', json.dumps({'instance': 'inst_chunk', 'state': 'running'})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inf_chunk_active', 'chunk', '{}', 2500.0),
            )
            # 3. Running request whose last output was >= 15 min ago -> IS hanging
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_stalled', json.dumps({'instance': 'inst_stalled', 'state': 'running', 'admitted_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_stalled', 'output', '{}', 1500.0),
            )
            # 4. Running request with only error/health events (no output/chunk) -> IS hanging
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_errors_only', json.dumps({'instance': 'inst_err', 'state': 'running', 'admitted_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_err', 'inference.error', '{}', 2590.0),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_err', 'mcp.health', '{}', 2595.0),
            )
            # 5. Queued request behind an actively streaming sibling -> NOT hanging:
            # an instance executes one turn at a time, so this is queue latency.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_queued_old', json.dumps({'instance': 'inst_out', 'state': 'queued', 'created_at': 1000.0})),
            )
            # 6. Queued request behind a silent sibling -> IS hanging.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_queued_stalled', json.dumps({'instance': 'inst_stalled', 'state': 'queued', 'created_at': 1000.0})),
            )
            conn.commit()
            conn.close()

            hanging = health_sidecar.check_hanging_requests(rt_db, max_age_seconds=900.0, now=2600.0)
            by_id = {h['request_id']: h for h in hanging}
            self.assertEqual(
                set(by_id.keys()),
                {'req_stalled', 'req_stalled_chunk', 'req_errors_only', 'req_queued_stalled'},
            )
            self.assertEqual(by_id['req_stalled']['idle_seconds'], 1100.0)
            self.assertNotIn('idle_seconds', by_id['req_stalled_chunk'])
            self.assertNotIn('idle_seconds', by_id['req_errors_only'])
            self.assertNotIn('idle_seconds', by_id['req_queued_stalled'])

    def test_hanging_requests_excludes_open_tool_call_up_to_declared_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            from cointos_scheduler import store
            store.configure_stream_log(conn, False)
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')

            def tool(event_type, call_id, at, timeout=None):
                data = {'id': call_id, 'sessionID': 'ses'}
                if timeout is not None:
                    data['input'] = {'command': 'sleep 330', 'timeout': timeout}
                conn.execute(
                    'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                    ('inst_tool', 'output',
                     json.dumps({'output': {'type': event_type, 'data': data}}), at),
                )

            # Open `sleep 330` with a declared 400 s timeout: real work, not a hang.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_tool_active',
                 json.dumps({'instance': 'inst_tool', 'state': 'running', 'started_at': 1000.0})),
            )
            tool('session.tool.called', 'call_sleep', 2300.0, timeout=400000)
            # A call whose declared timeout has elapsed no longer excuses silence.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_tool_expired',
                 json.dumps({'instance': 'inst_tool_expired', 'state': 'running', 'started_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool_expired', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {
                     'id': 'call_long', 'input': {'command': 'sleep 900', 'timeout': 400000}}}}), 2000.0),
            )
            # A tool without a declared timeout keeps the existing alert behaviour.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_tool_no_timeout',
                 json.dumps({'instance': 'inst_tool_plain', 'state': 'running', 'started_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool_plain', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {'id': 'call_plain'}}}), 2300.0),
            )
            # A completed call stops counting: its success event is the newest output.
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_tool_done',
                 json.dumps({'instance': 'inst_tool_done', 'state': 'running', 'started_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool_done', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {
                     'id': 'call_done', 'input': {'command': 'sleep 330', 'timeout': 400000}}}}), 2000.0),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool_done', 'output',
                 json.dumps({'output': {'type': 'session.tool.success', 'data': {'id': 'call_done'}}}), 2200.0),
            )
            conn.commit()
            conn.close()

            hanging = health_sidecar.check_hanging_requests(rt_db, max_age_seconds=300.0, now=2600.0)
            self.assertEqual(
                {h['request_id'] for h in hanging},
                {'req_tool_expired', 'req_tool_no_timeout', 'req_tool_done'},
            )

    def test_open_tool_call_ignores_events_after_probe_instant(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')

            def tool(event_type, call_id, at, timeout=None):
                data = {'id': call_id, 'sessionID': 'ses'}
                if timeout is not None:
                    data['input'] = {'command': 'sleep 900', 'timeout': timeout}
                conn.execute(
                    'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                    ('inst_tool', 'output',
                     json.dumps({'output': {'type': event_type, 'data': data}}), at),
                )

            # A slow probe captures now=2600 and then scans. At that instant the
            # benchmark call is still open; its success and the next tool call are
            # later facts and must not decide the probe.
            tool('session.tool.called', 'call_bench', 2400.0, timeout=1200000)
            tool('session.tool.success', 'call_bench', 2650.0)
            tool('session.tool.called', 'call_next', 2660.0)
            conn.commit()
            conn.close()

            conn = sqlite3.connect(rt_db)
            try:
                bounded = health_sidecar._open_tool_call(
                    conn, 'inst_tool', since=2300.0, until=2600.0
                )
                unbounded = health_sidecar._open_tool_call(
                    conn, 'inst_tool', since=2300.0
                )
            finally:
                conn.close()
            self.assertEqual(bounded, (2400.0, 1200.0))
            self.assertEqual(unbounded, (2660.0, None))

    def test_hanging_requests_bounds_tool_call_evidence_to_probe_instant(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            conn.execute(
                'INSERT INTO records VALUES (?, ?, ?)',
                ('requests', 'req_tool_bounded',
                 json.dumps({'instance': 'inst_tool', 'state': 'running', 'started_at': 1000.0})),
            )
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {
                     'id': 'call_bench', 'input': {'command': 'sleep 900', 'timeout': 1200000}}}}), 2200.0),
            )
            conn.commit()
            conn.close()

            with patch.object(
                health_sidecar, '_open_tool_call', wraps=health_sidecar._open_tool_call
            ) as wrapped:
                hanging = health_sidecar.check_hanging_requests(
                    rt_db, max_age_seconds=300.0, now=2600.0
                )
            self.assertEqual(hanging, [])
            self.assertTrue(wrapped.call_args_list)
            for call in wrapped.call_args_list:
                self.assertEqual(call.kwargs.get('until'), 2600.0)

    def test_inference_stalled_event_is_suppressed_while_declared_tool_call_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            from cointos_scheduler import store
            store.configure_stream_log(conn, False)
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            started = time.time() - 100.0
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {
                     'id': 'call_sleep', 'input': {'command': 'sleep 330', 'timeout': 400000}}}}), started),
            )
            conn.commit()
            conn.close()

            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True, runtime_db=rt_db)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=False):
                sidecar.handle_runtime_event({
                    'seq': 1, 'kind': 'inference.stalled', 'owner': 'inst_tool',
                    'data': {'id': 'job', 'backend': 'opencode-go/x', 'reason': 'no_native_progress'},
                })
                self.assertEqual(emitted, [])
                sidecar.handle_runtime_event({
                    'seq': 2, 'kind': 'inference.stalled', 'owner': 'inst_idle',
                    'data': {'id': 'job2', 'backend': 'opencode-go/x', 'reason': 'no_native_progress'},
                })
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][0][0], 'inference.failure')

    def test_late_buffered_stall_stays_suppressed_after_declared_tool_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            from cointos_scheduler import store
            store.configure_stream_log(conn, False)
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            event_at = time.time() - 30.0
            started_at = event_at - 313.2
            def tool(event_type, call_id, at, timeout=None):
                data = {'id': call_id}
                if timeout is not None:
                    data['input'] = {'timeout': timeout}
                conn.execute(
                    'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                    ('inst_tool', 'output',
                     json.dumps({'output': {'type': event_type, 'data': data}}), at),
                )
            tool('session.tool.called', 'call_gradle', started_at, timeout=1500000)
            # The tool returned before the reconnecting sidecar processed the
            # buffered stall event; the event instant still had it running.
            tool('session.tool.success', 'call_gradle', event_at + 19.1)
            conn.commit()
            conn.close()

            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True, runtime_db=rt_db)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=False):
                sidecar.handle_runtime_event({
                    'seq': 1, 'at': event_at, 'kind': 'inference.stalled', 'owner': 'inst_tool',
                    'data': {'id': 'job', 'backend': 'openai/gpt-6.3-astra',
                             'reason': 'no_native_progress', 'seconds': 300},
                })
            self.assertEqual(emitted, [])

    def test_inference_stalled_queued_behind_active_local_turn_stays_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=True):
                sidecar.handle_runtime_event({
                    'seq': 4, 'kind': 'inference.stalled', 'owner': 'inst_queued',
                    'data': {'id': 'job', 'backend': 'local',
                             'reason': 'no_native_progress', 'seconds': 300},
                })
            self.assertEqual(emitted, [])

    def test_inference_stalled_with_idle_engine_still_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=False):
                sidecar.handle_runtime_event({
                    'seq': 5, 'kind': 'inference.stalled', 'owner': 'inst_wedged',
                    'data': {'id': 'job', 'backend': 'local',
                             'reason': 'no_native_progress', 'seconds': 300},
                })
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][0][0], 'inference.failure')

    def test_engine_busy_for_another_owner_reads_content_free_telemetry(self):
        telemetry = {'requests': [
            {'instance': 'inst_busy', 'reading': True, 'executing': True, 'decoding': False},
            {'instance': 'inst_queued', 'reading': False, 'executing': False, 'decoding': False},
        ]}

        class _Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        helper = health_sidecar.engine_busy_for_another_owner
        with patch.object(health_sidecar.urllib.request, 'urlopen',
                          return_value=_Response(json.dumps(telemetry).encode())):
            self.assertTrue(helper('http://127.0.0.1:4212', 'tok', 'inst_queued'))
            self.assertFalse(helper('http://127.0.0.1:4212', 'tok', 'inst_busy'))
        # Both owners busy: the queried owner is running, so its silence is its own turn.
        both = {'requests': [
            {'instance': 'inst_busy', 'reading': True},
            {'instance': 'inst_queued', 'reading': True},
        ]}
        with patch.object(health_sidecar.urllib.request, 'urlopen',
                          return_value=_Response(json.dumps(both).encode())):
            self.assertFalse(helper('http://127.0.0.1:4212', 'tok', 'inst_queued'))
        # Unreachable engine must not suppress the alert.
        with patch.object(health_sidecar.urllib.request, 'urlopen', side_effect=OSError('down')):
            self.assertFalse(helper('http://127.0.0.1:4212', 'tok', 'inst_queued'))

    def test_inference_stalled_suppressed_for_declared_tool_longer_than_scan_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL)')
            from cointos_scheduler import store
            store.configure_stream_log(conn, False)
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            event_at = time.time()
            started_at = event_at - 2000.0
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst_tool', 'output',
                 json.dumps({'output': {'type': 'session.tool.called', 'data': {
                     'id': 'call_long', 'input': {'command': 'long bounded work', 'timeout': 2400000}}}}),
                 started_at),
            )
            conn.commit()
            conn.close()

            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True, runtime_db=rt_db)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=False):
                sidecar.handle_runtime_event({
                    'seq': 1, 'at': event_at, 'kind': 'inference.stalled', 'owner': 'inst_tool',
                    'data': {'id': 'job', 'backend': 'opencode-go/x',
                             'reason': 'no_native_progress', 'seconds': 300},
                })
            self.assertEqual(emitted, [])

    def test_inference_stalled_without_declared_tool_timeout_remains_alertable(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt_db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(rt_db)
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            now = time.time()
            for event_type, at in (
                ('session.tool.called', now - 306),
                ('session.tool.progress', now - 83),
            ):
                conn.execute(
                    'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                    ('inst_tool', 'output', json.dumps({'output': {
                        'type': event_type, 'data': {'id': 'call_unbounded', 'input': {}},
                    }}), at),
                )
            conn.commit()
            conn.close()

            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True, runtime_db=rt_db)
            emitted = []
            with patch.object(sidecar, 'emit', side_effect=lambda *a, **k: emitted.append((a, k))), \
                 patch.object(health_sidecar, 'engine_busy_for_another_owner', return_value=False):
                sidecar.handle_runtime_event({
                    'seq': 3, 'kind': 'inference.stalled', 'owner': 'inst_tool',
                    'data': {'id': 'job', 'backend': 'github-copilot/test',
                             'reason': 'no_native_progress', 'seconds': 300},
                })
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][0][0], 'inference.failure')

    def test_psi_stall_delta_filters_spurious_initial_wakeup(self):
        baseline_txt = (
            'some avg10=0.00 avg60=0.00 avg300=0.00 total=575890505\n'
            'full avg10=0.00 avg60=0.00 avg300=0.00 total=527786762\n'
        )
        baseline = health_sidecar.parse_psi_some_total(baseline_txt)
        self.assertEqual(baseline, 575890505)

        # Spurious first-window POLLPRI after trigger registration (+49 us) -> suppressed
        spurious_txt = (
            'some avg10=0.00 avg60=0.00 avg300=0.00 total=575890554\n'
            'full avg10=0.00 avg60=0.00 avg300=0.00 total=527786800\n'
        )
        triggered, cur_total, delta_us = health_sidecar.check_psi_stall_delta(baseline, spurious_txt)
        self.assertFalse(triggered)
        self.assertEqual(cur_total, 575890554)
        self.assertEqual(delta_us, 49)

        # Genuine memory stall (+650,000 us >= 500,000 us) -> triggers
        real_txt = (
            'some avg10=12.50 avg60=2.10 avg300=0.40 total=576540554\n'
            'full avg10=8.00 avg60=1.20 avg300=0.20 total=528200000\n'
        )
        triggered2, cur_total2, delta_us2 = health_sidecar.check_psi_stall_delta(cur_total, real_txt)
        self.assertTrue(triggered2)
        self.assertEqual(cur_total2, 576540554)
        self.assertEqual(delta_us2, 650000)

    def test_pressure_vmstat_is_fixed_metadata_and_tolerates_missing_counters(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'vmstat'
            path.write_text(
                'pswpout 123\nworkingset_refault_file 456\ncompact_stall 7\n'
                'unrelated_counter 999\npgmajfault invalid\noom_kill -1\n'
            )
            self.assertEqual(health_sidecar.read_pressure_vmstat(path), {
                'pswpout': 123, 'workingset_refault_file': 456, 'compact_stall': 7,
            })
            self.assertEqual(health_sidecar.read_pressure_vmstat(Path(tmp) / 'absent'), {})

    def test_pressure_vmstat_evidence_does_not_invent_missing_or_reset_deltas(self):
        evidence = health_sidecar.pressure_vmstat_evidence(
            {'pswpout': 100, 'compact_stall': 10, 'pgmajfault': 90},
            {'pswpout': 105, 'compact_stall': 8, 'workingset_refault_file': 42},
            1.25,
        )
        self.assertEqual(evidence['vmstat_delta'], {'pswpout': 5})
        self.assertEqual(evidence['vmstat']['workingset_refault_file'], 42)
        self.assertEqual(evidence['vmstat_interval_seconds'], 1.25)
        self.assertGreater(evidence['page_size_bytes'], 0)
        self.assertEqual(
            health_sidecar.pressure_vmstat_evidence({}, {}, 0)['vmstat_delta'], {},
        )

    def test_psi_watcher_attaches_pretrigger_vmstat_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            order: list[str] = []

            def rec(name, vals):
                it = iter(vals)

                def _fn():
                    order.append(name)
                    return next(it)

                return _fn

            with patch.object(health_sidecar, 'STOP_EVENT') as stop, \
                 patch.object(health_sidecar.os, 'open', return_value=999), \
                 patch.object(health_sidecar.os, 'write'), \
                 patch.object(health_sidecar.os, 'close'), \
                 patch.object(health_sidecar.select, 'poll') as poll, \
                 patch.object(Path, 'read_text', side_effect=[
                     'some total=1000000', 'some total=1600000',
                 ]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_zones', side_effect=rec('zones', [
                     {'zones': [{'free': 100}]}, {'zones': [{'free': 20}]},
                 ])) as zones, \
                 patch.object(health_sidecar, 'read_pressure_buddyinfo', side_effect=rec('buddy', [
                     {'zones': [{'zone': 'Normal', 'orders': [10, 1]}]},
                     {'zones': [{'zone': 'Normal', 'orders': [10, 0]}]},
                 ])) as buddy, \
                 patch.object(health_sidecar, 'read_pressure_vmstat', side_effect=rec('vmstat', [
                     {'workingset_refault_file': 100, 'compact_stall': 10},
                     {'workingset_refault_file': 120, 'compact_stall': 12},
                 ])), \
                 patch.object(health_sidecar, 'read_process_io', side_effect=rec('io', [
                     {'samples': {
                         42: {'start_ticks': 5, 'ppid': 1, 'comm': 'grep', 'read_bytes': 100, 'write_bytes': 0},
                         43: {'start_ticks': 6, 'ppid': 1, 'comm': 'curl', 'read_bytes': 0, 'write_bytes': 1000},
                     }},
                     {'samples': {
                         42: {'start_ticks': 5, 'ppid': 1, 'comm': 'grep', 'read_bytes': 2100, 'write_bytes': 0},
                         43: {'start_ticks': 6, 'ppid': 1, 'comm': 'curl', 'read_bytes': 0, 'write_bytes': 21000},
                     }},
                 ])), \
                 patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={
                     'halogen': [{'pid': 99, 'rss_file_gib': 51.0, 'kfd_evicted_ms': 1234}],
                     'top_rss_comms': [{'comm': 'vivado', 'count': 4, 'rss_gib': 12.0}],
                     'examined': 10, 'skipped': 0, 'truncated': False,
                 }) as kfd_snap, \
                 patch.object(health_sidecar.time, 'monotonic', side_effect=[10.0, 10.0, 11.0, 11.0]), \
                 patch.object(sc, 'emit') as emit:
                stop.is_set.side_effect = [False, False, True, True]
                poll.return_value.poll.return_value = [(999, health_sidecar.select.POLLPRI)]
                sc.watch_memory_psi()
            emit.assert_called_once()
            self.assertEqual(emit.call_args.args[:2], ('memory.pressure', 'host-ram'))
            details = emit.call_args.args[-1]
            self.assertEqual(details['stall_delta_ms'], 600.0)
            self.assertEqual(zones.call_count, 2)
            self.assertEqual(buddy.call_count, 2)
            kfd_snap.assert_called_once_with()
            self.assertEqual(details['kfd_memory']['halogen'][0]['kfd_evicted_ms'], 1234)
            # Pre-trigger zone/buddy baselines precede slower process scanning.
            self.assertEqual(order, ['vmstat', 'zones', 'buddy', 'io', 'zones', 'buddy', 'vmstat', 'io'])
            self.assertEqual(details['zone_watermarks'], {
                'before': {'zones': [{'free': 100}]},
                'after': {'zones': [{'free': 20}]},
            })
            self.assertEqual(details['buddyinfo'], {
                'before': {'zones': [{'zone': 'Normal', 'orders': [10, 1]}]},
                'after': {'zones': [{'zone': 'Normal', 'orders': [10, 0]}]},
            })
            self.assertEqual(details['vmstat_delta'], {
                'workingset_refault_file': 20, 'compact_stall': 2,
            })
            self.assertEqual(details['vmstat_interval_seconds'], 1.0)
            self.assertEqual(details['process_io']['top_readers'][0]['pid'], 42)
            self.assertEqual(details['process_io']['top_readers'][0]['read_bytes_delta'], 2000)
            self.assertEqual(details['process_io']['top_writers'][0]['pid'], 43)
            self.assertEqual(details['process_io']['top_writers'][0]['write_bytes_delta'], 20000)

    def test_psi_watcher_does_not_take_posttrigger_zones_without_real_stall(self):
        for ready in ([], [(999, health_sidecar.select.POLLPRI)]):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as tmp:
                sc = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
                with patch.object(health_sidecar, 'STOP_EVENT') as stop, \
                     patch.object(health_sidecar.os, 'open', return_value=999), \
                     patch.object(health_sidecar.os, 'write'), \
                     patch.object(health_sidecar.os, 'close'), \
                     patch.object(health_sidecar.select, 'poll') as poll, \
                     patch.object(Path, 'read_text', return_value='some total=1000000'), \
                     patch.object(health_sidecar, 'read_pressure_vmstat', return_value={}), \
                     patch.object(health_sidecar, 'read_process_io', return_value={}), \
                     patch.object(health_sidecar, 'read_pressure_zones', return_value={}) as zones, \
                     patch.object(health_sidecar, 'read_pressure_buddyinfo', return_value={}) as buddy, \
                     patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={}) as kfd_snap, \
                     patch.object(sc, 'emit') as emit:
                    stop.is_set.side_effect = [False, False, True, True]
                    poll.return_value.poll.return_value = ready
                    sc.watch_memory_psi()
                zones.assert_called_once_with()
                buddy.assert_called_once_with()
                kfd_snap.assert_not_called()
                emit.assert_not_called()

    def test_psi_watcher_retains_previous_baseline_across_poll_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            with patch.object(health_sidecar, 'STOP_EVENT') as stop, \
                 patch.object(health_sidecar.os, 'open', return_value=999), \
                 patch.object(health_sidecar.os, 'write'), \
                 patch.object(health_sidecar.os, 'close'), \
                 patch.object(health_sidecar.select, 'poll') as poll, \
                 patch.object(Path, 'read_text', side_effect=[
                     'some total=1000000',   # startup
                     'some total=5000000',   # after idle poll 0 (4s of earlier drift)
                     'some total=5400000',   # after idle poll 1 (400ms stall started mid-window)
                     'some total=5650000',   # POLLPRI 0.3s into poll 2 (+650ms since poll 1 start)
                 ]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_zones', side_effect=[
                     {'zones': [{'free': 2000}]},  # poll 0 before
                     {'zones': [{'free': 1000}]},  # poll 1 before (pre-stall)
                     {'zones': [{'free': 950}]},   # poll 2 before (mid/post-stall)
                     {'zones': [{'free': 940}]},   # poll 2 after
                 ]), \
                 patch.object(health_sidecar, 'read_pressure_buddyinfo', side_effect=[
                     {'zones': [{'zone': 'Normal', 'orders': [10, 5]}]},
                     {'zones': [{'zone': 'Normal', 'orders': [10, 4]}]},
                     {'zones': [{'zone': 'Normal', 'orders': [10, 0]}]},
                     {'zones': [{'zone': 'Normal', 'orders': [10, 0]}]},
                 ]), \
                 patch.object(health_sidecar, 'read_pressure_vmstat', side_effect=[
                     {'compact_stall': 5},    # poll 0 before
                     {'compact_stall': 10},   # poll 1 before (pre-stall)
                     {'compact_stall': 50},   # poll 2 before (after burst)
                     {'compact_stall': 55},   # poll 2 after
                 ]), \
                 patch.object(health_sidecar, 'read_process_io', side_effect=[
                     {'samples': {42: {'start_ticks': 5, 'ppid': 1, 'comm': 'rg', 'read_bytes': 0}}},
                     {'samples': {42: {'start_ticks': 5, 'ppid': 1, 'comm': 'rg', 'read_bytes': 100}}},
                     {'samples': {42: {'start_ticks': 5, 'ppid': 1, 'comm': 'rg', 'read_bytes': 500000100}}},
                     {'samples': {42: {'start_ticks': 5, 'ppid': 1, 'comm': 'rg', 'read_bytes': 500000100}}},
                 ]), \
                 patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={}), \
                 patch.object(health_sidecar.time, 'monotonic', side_effect=[
                     10.0, 10.0,   # poll 0 vm_started, io_started
                     12.0, 12.0,   # poll 1 vm_started, io_started
                     14.0, 14.0,   # poll 2 vm_started, io_started
                     14.3,         # poll 2 wakeup now_mono
                     14.3, 14.3,   # poll 2 vm_after, io_after
                 ]), \
                 patch.object(sc, 'emit') as emit:
                stop.is_set.side_effect = [False, False, False, False, True, True]
                poll.return_value.poll.side_effect = [
                    [],
                    [],
                    [(999, health_sidecar.select.POLLPRI)],
                ]
                sc.watch_memory_psi()
            emit.assert_called_once()
            details = emit.call_args.args[-1]
            self.assertEqual(details['stall_delta_ms'], 650.0)
            self.assertEqual(details['zone_watermarks']['before'], {'zones': [{'free': 1000}]})
            self.assertEqual(details['zone_watermarks']['after'], {'zones': [{'free': 940}]})
            self.assertEqual(details['buddyinfo']['before'], {'zones': [{'zone': 'Normal', 'orders': [10, 4]}]})
            self.assertEqual(details['vmstat_delta'], {'compact_stall': 45})
            self.assertEqual(details['vmstat_interval_seconds'], 2.3)
            self.assertEqual(details['process_io']['top_readers'][0]['read_bytes_delta'], 500000000)

    def test_psi_watcher_suppresses_spurious_pollpri_after_prior_idle_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            with patch.object(health_sidecar, 'STOP_EVENT') as stop, \
                 patch.object(health_sidecar.os, 'open', return_value=999), \
                 patch.object(health_sidecar.os, 'write'), \
                 patch.object(health_sidecar.os, 'close'), \
                 patch.object(health_sidecar.select, 'poll') as poll, \
                 patch.object(Path, 'read_text', side_effect=[
                     'some total=1000000',   # startup
                     'some total=5000000',   # idle poll 0 accumulated earlier drift
                     'some total=5000000',   # idle poll 1 quiet
                     'some total=5000049',   # spurious POLLPRI (+49 us)
                 ]), \
                 patch.object(health_sidecar, 'read_pressure_vmstat', return_value={}), \
                 patch.object(health_sidecar, 'read_process_io', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_zones', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_buddyinfo', return_value={}), \
                 patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={}), \
                 patch.object(health_sidecar.time, 'monotonic', side_effect=[
                     10.0, 10.0, 12.0, 12.0, 14.0, 14.0, 14.2,
                 ]), \
                 patch.object(sc, 'emit') as emit:
                stop.is_set.side_effect = [False, False, False, False, True, True]
                poll.return_value.poll.side_effect = [
                    [],
                    [],
                    [(999, health_sidecar.select.POLLPRI)],
                ]
                sc.watch_memory_psi()
            emit.assert_not_called()

    def test_outage_alert_bypasses_advisory_global_spawn_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            sc = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                cooldown_seconds=3600.0,
                global_spawn_cooldown_seconds=1800.0,
                dry_run=False,
            )
            fake_proc = type('P', (), {'pid': 12345, 'returncode': 0, 'poll': lambda self: 0})()
            with patch.object(sc, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, '_stop_diag_scope'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=fake_proc) as popen:
                sc.emit('inference.kv_cache_miss', 'local', 'high', 'cache miss', {})
                self.assertEqual(popen.call_count, 1)
                # Another advisory alert is blocked by global cooldown
                sc.emit('memory.high', 'host-swap', 'high', 'swap high', {})
                self.assertEqual(popen.call_count, 1)
                # An actual outage alert bypasses the advisory global cooldown
                sc.emit('pipeline.delivery_stuck', 'cointos', 'high', 'delivery stuck', {})
                self.assertEqual(popen.call_count, 2)
                # A second non-critical outage alert skipped during global cooldown must
                # NOT stamp its per-alert cooldown
                sc.emit('service.down', 'example-service', 'high', 'service down', {})
                self.assertEqual(popen.call_count, 2)
                self.assertNotIn('service.down:example-service', sc._state['cooldowns'])


    def test_persistent_knowledge_tree_initialized_and_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'sidecar'
            kt_dir = health_sidecar.ensure_knowledge_tree(state)
            orient = kt_dir / 'where' / 'am' / 'i.md'
            self.assertTrue(orient.is_file())
            orient.write_text('custom orientation\n', encoding='utf-8')
            health_sidecar.ensure_knowledge_tree(state)
            self.assertEqual(orient.read_text(encoding='utf-8'), 'custom orientation\n')

    def test_flex_events_pipeline_matches_server_assigned_event_id(self):
        class _FakeResp:
            def __init__(self, payload):
                self._raw = json.dumps(payload).encode('utf-8')
            def read(self):
                return self._raw
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        captured = {}
        def _fake_urlopen(req, timeout=5.0):
            if req.full_url.endswith('/streams') and req.method == 'POST':
                return _FakeResp({'id': health_sidecar.PROBE_STREAM})
            if req.full_url.endswith('/events') and req.method == 'POST':
                body = json.loads(req.data.decode('utf-8'))
                captured['op'] = body['id']
                captured['payload'] = body['payload']
                # cointos treats request `id` as idempotency operation key and assigns `evt_<hex>`
                return _FakeResp({
                    'id': 'evt_serverassigned1234',
                    'seq': 42,
                    'stream': body['stream'],
                    'type': body['type'],
                    'payload': body['payload'],
                })
            if '/events?stream=' in req.full_url:
                return _FakeResp([{
                    'id': 'evt_serverassigned1234',
                    'seq': 42,
                    'stream': health_sidecar.PROBE_STREAM,
                    'type': 'health.probe',
                    'payload': captured['payload'],
                }])
            raise AssertionError(f'unexpected URL {req.full_url}')

        with patch.object(health_sidecar.urllib.request, 'urlopen', side_effect=_fake_urlopen):
            ok, info = health_sidecar.flex_events_pipeline('http://127.0.0.1:4222', 'tok')
        self.assertTrue(ok, info)
        self.assertEqual(info, 'seq=42')
        self.assertEqual(captured['payload'].get('probe_id'), captured['op'])

        # Missing event from GET /events still fails cleanly
        def _fake_urlopen_missing(req, timeout=5.0):
            if req.full_url.endswith('/streams'):
                return _FakeResp({'id': health_sidecar.PROBE_STREAM})
            if req.full_url.endswith('/events') and req.method == 'POST':
                return _FakeResp({'id': 'evt_missing999', 'seq': 43})
            return _FakeResp([])

        with patch.object(health_sidecar.urllib.request, 'urlopen', side_effect=_fake_urlopen_missing):
            ok2, info2 = health_sidecar.flex_events_pipeline('http://127.0.0.1:4222', 'tok')
        self.assertFalse(ok2)
        self.assertIn('evt_missing999', info2)

    def test_flex_events_pipeline_identifies_each_timeout_stage(self):
        class Response:
            def __init__(self, value):
                self.raw = json.dumps(value).encode()
            def read(self):
                return self.raw
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        for index, stage in enumerate(('POST /streams', 'POST /events', 'GET /events')):
            replies = [
                Response({'id': health_sidecar.PROBE_STREAM}),
                Response({'id': 'evt_probe', 'seq': 42}),
            ][:index] + [TimeoutError('timed out')]
            with self.subTest(stage=stage), patch.object(
                    health_sidecar.urllib.request, 'urlopen', side_effect=replies) as opened:
                ok, info = health_sidecar.flex_events_pipeline('http://localhost', 'tok')
                self.assertFalse(ok)
                self.assertEqual(info, stage + ': timed out')
                self.assertEqual(opened.call_count, index + 1)

    def test_check_stalled_inference_skips_explicitly_parked_instances(self):
        class _Resp:
            def read(self):
                return json.dumps({'instances': {
                    'event_paused': {'running': 1, 'queued': 0, 'updated_at': 700.0},
                    'event_live': {'running': 1, 'queued': 0, 'updated_at': 700.0},
                }}).encode('utf-8')
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            conn.execute("INSERT INTO records VALUES('instances','event_paused',?)",
                         (json.dumps({'id': 'event_paused', 'state': 'paused'}),))
            conn.execute("INSERT INTO records VALUES('instances','event_live',?)",
                         (json.dumps({'id': 'event_live', 'state': 'active'}),))
            conn.commit()
            conn.close()
            with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_Resp()):
                stalled = health_sidecar.check_stalled_inference(
                    'http://runtime', 'tok', stall_seconds=180.0, now=1000.0, runtime_db=db)
                unfiltered = health_sidecar.check_stalled_inference(
                    'http://runtime', 'tok', stall_seconds=180.0, now=1000.0)
            self.assertEqual([item['instance'] for item in stalled], ['event_live'])
            self.assertEqual({item['instance'] for item in unfiltered},
                             {'event_paused', 'event_live'})

    def test_check_stalled_inference_ignores_prior_idle_time_for_newly_queued_request(self):
        def _resp(payload):
            class _R:
                def read(self):
                    return json.dumps(payload).encode('utf-8')
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
            return _R()

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            for inst in ('event_fresh', 'event_genuinely_queued', 'event_running_stale'):
                conn.execute("INSERT INTO records VALUES('instances',?,?)",
                             (inst, json.dumps({'id': inst, 'state': 'idle'})))
            # Previous turn completed at t=595; brand-new request arrived at t=997.
            conn.execute("INSERT INTO records VALUES('requests','req_old_done',?)", (json.dumps({
                'id': 'req_old_done', 'instance': 'event_fresh', 'state': 'complete', 'created_at': 580.0,
            }),))
            conn.execute("INSERT INTO records VALUES('requests','req_new',?)", (json.dumps({
                'id': 'req_new', 'instance': 'event_fresh', 'state': 'running', 'created_at': 997.0,
            }),))
            # Old stalled request plus a newer arrival must still use the earliest active request.
            conn.execute("INSERT INTO records VALUES('requests','req_stuck',?)", (json.dumps({
                'id': 'req_stuck', 'instance': 'event_genuinely_queued', 'state': 'running', 'created_at': 800.0,
            }),))
            conn.execute("INSERT INTO records VALUES('requests','req_later',?)", (json.dumps({
                'id': 'req_later', 'instance': 'event_genuinely_queued', 'state': 'queued', 'created_at': 995.0,
            }),))
            # Running instance with a fresh request must still be flagged by its stale updated_at.
            conn.execute("INSERT INTO records VALUES('requests','req_running',?)", (json.dumps({
                'id': 'req_running', 'instance': 'event_running_stale', 'state': 'running', 'created_at': 995.0,
            }),))
            conn.commit()
            conn.close()

            payload = {'instances': {
                'event_fresh': {'running': 0, 'queued': 1, 'updated_at': 595.0, 'generated_tokens': None},
                'event_genuinely_queued': {'running': 0, 'queued': 1, 'updated_at': 595.0, 'generated_tokens': None},
                'event_running_stale': {'running': 1, 'queued': 0, 'updated_at': 595.0, 'generated_tokens': 128},
            }}
            with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_resp(payload)):
                stalled = health_sidecar.check_stalled_inference(
                    'http://runtime', 'tok', stall_seconds=180.0, now=1000.0, runtime_db=db)
            by_id = {item['instance']: item for item in stalled}
            self.assertNotIn('event_fresh', by_id)
            self.assertIn('event_genuinely_queued', by_id)
            self.assertEqual(by_id['event_genuinely_queued']['stale_seconds'], 200.0)
            self.assertIn('event_running_stale', by_id)
            self.assertEqual(by_id['event_running_stale']['stale_seconds'], 405.0)

            # Once event_fresh's new request actually sits queued for >= 180s, it fires.
            with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_resp(payload)):
                later = health_sidecar.check_stalled_inference(
                    'http://runtime', 'tok', stall_seconds=180.0, now=1180.0, runtime_db=db)
            later_by_id = {item['instance']: item for item in later}
            self.assertIn('event_fresh', later_by_id)
            self.assertEqual(later_by_id['event_fresh']['stale_seconds'], 183.0)

    def test_check_stalled_inference_tracks_last_idle_and_queued_at(self):
        def _resp(payload):
            class _R:
                def read(self):
                    return json.dumps(payload).encode('utf-8')
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
            return _R()

        last_idle: dict[str, float] = {}
        # Poll 1: instance is idle (e.g. executing a long tool call) with old updated_at.
        idle_payload = {'instances': {
            'event_tool': {'running': 0, 'queued': 0, 'updated_at': 500.0},
            'event_gone': {'running': 0, 'queued': 0, 'updated_at': 500.0},
        }}
        with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_resp(idle_payload)):
            self.assertEqual(
                health_sidecar.check_stalled_inference('http://runtime', 'tok', stall_seconds=180.0, now=940.0, last_idle=last_idle),
                [],
            )
        self.assertEqual(last_idle, {'event_tool': 940.0, 'event_gone': 940.0})

        # Poll 2: transitions to queued with stale previous updated_at; also check explicit queued_at.
        queued_payload = {'instances': {
            'event_tool': {'running': 0, 'queued': 1, 'updated_at': 500.0},
            'event_new_fresh': {'running': 0, 'queued': 1, 'updated_at': 500.0, 'queued_at': 995.0},
            'event_brand_new_stuck': {'running': 0, 'queued': 1, 'updated_at': None, 'queued_at': 800.0},
        }}
        with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_resp(queued_payload)):
            stalled = health_sidecar.check_stalled_inference(
                'http://runtime', 'tok', stall_seconds=180.0, now=1000.0, last_idle=last_idle)
        self.assertEqual([item['instance'] for item in stalled], ['event_brand_new_stuck'])
        self.assertEqual(stalled[0]['stale_seconds'], 200.0)
        self.assertNotIn('event_gone', last_idle)

        # Poll 3: if event_tool stays queued 180s past last_idle, it fires.
        with patch.object(health_sidecar.urllib.request, 'urlopen', return_value=_resp(queued_payload)):
            stalled2 = health_sidecar.check_stalled_inference(
                'http://runtime', 'tok', stall_seconds=180.0, now=1120.0, last_idle=last_idle)
        by_id = {item['instance']: item for item in stalled2}
        self.assertIn('event_tool', by_id)
        self.assertEqual(by_id['event_tool']['stale_seconds'], 180.0)
        self.assertNotIn('event_new_fresh', by_id)

    def test_stalled_inference_consumes_real_request_queue_timestamp(self):
        import io
        from cointos_scheduler import inference_control, metrics

        with patch('cointos_scheduler.metrics.time.time', return_value=100.0):
            oldest = metrics.new(instance='queued')
        with patch('cointos_scheduler.metrics.time.time', return_value=270.0):
            newest = metrics.new(instance='queued')
        service = {'config': {'backends': {}, 'slice_seconds': 5},
                   'request_metrics': {'old': oldest, 'new': newest}}
        for now, expected in ((279.0, []), (280.0, ['queued']), (300.0, ['queued'])):
            payload = inference_control.snapshot(service)
            with patch.object(health_sidecar.urllib.request, 'urlopen',
                              return_value=io.BytesIO(json.dumps(payload).encode())):
                stalled = health_sidecar.check_stalled_inference(
                    'http://runtime', 'tok', stall_seconds=180.0, now=now)
            self.assertEqual([item['instance'] for item in stalled], expected)
            self.assertIsNone(payload['instances']['queued']['updated_at'])
        del service['request_metrics']['old']
        payload = inference_control.snapshot(service)
        with patch.object(health_sidecar.urllib.request, 'urlopen',
                          return_value=io.BytesIO(json.dumps(payload).encode())):
            self.assertEqual(health_sidecar.check_stalled_inference(
                'http://runtime', 'tok', stall_seconds=180.0, now=300.0), [])

    def test_hanging_requests_skip_parked_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            for ident, state in (('event_paused', 'paused'), ('event_live', 'active')):
                conn.execute("INSERT INTO records VALUES('instances',?,?)",
                             (ident, json.dumps({'id': ident, 'state': state})))
            for request_id, instance in (('req_paused', 'event_paused'), ('req_live', 'event_live')):
                conn.execute("INSERT INTO records VALUES('requests',?,?)", (request_id, json.dumps({
                    'id': request_id, 'instance': instance, 'state': 'queued', 'admitted_at': 100.0})))
            conn.commit()
            conn.close()
            hanging = health_sidecar.check_hanging_requests(db, max_age_seconds=300.0, now=1000.0)
        self.assertEqual([item['request_id'] for item in hanging], ['req_live'])

    def test_hanging_requests_preserves_blocking_wait_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            for flags in (
                {'blocking_wait': True, 'awaiting_event': True},
                {'blocking_wait': False, 'awaiting_event': True},
                {'blocking_wait': True, 'awaiting_event': False},
                {},
            ):
                with self.subTest(flags=flags):
                    conn.execute("DELETE FROM records")
                    conn.execute("INSERT INTO records VALUES('instances','waiting',?)", (json.dumps({
                        'state': 'idle', 'wait_after_requests': ['baseline', 'queued'], **flags,
                    }),))
                    for ident, state in (('baseline', 'running'), ('new', 'running'), ('queued', 'queued')):
                        conn.execute("INSERT INTO records VALUES('requests',?,?)", (ident, json.dumps({
                            'instance': 'waiting', 'state': state, 'admitted_at': 100.0,
                        })))
                    conn.commit()
                    hanging = health_sidecar.check_hanging_requests(db, max_age_seconds=300.0, now=1000.0)
                    expected = {'new', 'queued'}
                    if not (flags.get('blocking_wait') and flags.get('awaiting_event')):
                        expected.add('baseline')
                    self.assertEqual({item['request_id'] for item in hanging}, expected)
            conn.close()

    def test_hanging_requests_recognizes_completed_metrics_without_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            conn.execute('CREATE INDEX events_kind ON events(kind, seq)')
            conn.executemany(
                "INSERT INTO records VALUES (?, ?, ?)",
                [
                    # 1. Private instance (diagnostics=false) with no output/chunk events,
                    #    but a recent completed inference metric -> NOT hanging.
                    ('instances', 'inst_priv_active', json.dumps({
                        'state': 'idle', 'privacy': {'diagnostics': False, 'completed_turns': 'retain'},
                    })),
                    ('requests', 'req_priv_active', json.dumps({
                        'instance': 'inst_priv_active', 'state': 'running', 'admitted_at': 1000.0,
                    })),
                    ('metrics', 'inf_priv_complete', json.dumps({
                        'instance': 'inst_priv_active', 'state': 'complete', 'recorded_at': 1550.0,
                    })),
                    # 2. Queued request behind that actively completing private turn -> NOT
                    # hanging: the instance is progressing, so the wait is queue latency.
                    ('requests', 'req_priv_queued', json.dumps({
                        'instance': 'inst_priv_active', 'state': 'queued', 'created_at': 1000.0,
                    })),
                    # 2b. Queued request behind a silent sibling -> IS hanging.
                    ('requests', 'req_priv_queued_stalled', json.dumps({
                        'instance': 'inst_priv_failed', 'state': 'queued', 'created_at': 1000.0,
                    })),
                    # 3. Private instance whose only recent metrics failed or were uncertain -> IS hanging.
                    ('requests', 'req_priv_failed', json.dumps({
                        'instance': 'inst_priv_failed', 'state': 'running', 'admitted_at': 1000.0,
                    })),
                    ('metrics', 'inf_priv_failed', json.dumps({
                        'instance': 'inst_priv_failed', 'state': 'failed', 'recorded_at': 1580.0,
                    })),
                    ('metrics', 'inf_priv_uncertain', json.dumps({
                        'instance': 'inst_priv_failed', 'state': 'uncertain', 'recorded_at': 1590.0,
                    })),
                    # 4. Private instance that completed a turn earlier, then went silent >= 300s -> IS hanging.
                    ('requests', 'req_priv_stale', json.dumps({
                        'instance': 'inst_priv_stale', 'state': 'running', 'admitted_at': 1000.0,
                    })),
                    ('metrics', 'inf_priv_stale', json.dumps({
                        'instance': 'inst_priv_stale', 'state': 'complete', 'recorded_at': 1200.0,
                    })),
                    # 5. Completed metric that predates the running request -> IS hanging.
                    ('requests', 'req_priv_predated', json.dumps({
                        'instance': 'inst_priv_predated', 'state': 'running', 'admitted_at': 1300.0,
                    })),
                    ('metrics', 'inf_priv_predated', json.dumps({
                        'instance': 'inst_priv_predated', 'state': 'complete', 'recorded_at': 1299.0,
                    })),
                    # 6. Corrupt metric row must be ignored safely.
                    ('metrics', 'inf_corrupt', '{bad json'),
                ],
            )
            for kind in ('metrics', 'requests'):
                conn.executemany("INSERT INTO records VALUES (?, ?, ?)", (
                    (kind, str(i), '{"instance":"old","state":"complete","recorded_at":1}')
                    for i in range(1000)
                ))
            cursor = conn.execute("SELECT MAX(rowid) FROM records WHERE kind='metrics'").fetchone()[0]
            conn.commit()
            conn.close()

            # Upgrade a populated store, including the malformed legacy metric.
            from cointos_scheduler import store
            store.initialize(db.parent)
            queries = []
            connect = sqlite3.connect

            # An index name alone doesn't prove a range seek. Count VM work
            # while growing history without changing the live set.
            def probe(cursor):
                steps = 0

                def tick():
                    nonlocal steps
                    steps += 1

                def traced(*args, **kwargs):
                    reader = connect(*args, **kwargs)
                    reader.set_trace_callback(queries.append)
                    reader.set_progress_handler(tick, 1)
                    return reader

                with patch.object(sqlite3, 'connect', traced):
                    hanging = health_sidecar.check_hanging_requests(db, max_age_seconds=300.0, now=1600.0)
                    self.assertEqual(health_sidecar.check_kv_cache_misses(db, 0), (cursor, []))
                    self.assertEqual(health_sidecar.check_kv_cache_misses(db, cursor), (cursor, []))
                self.assertEqual(
                    {item['request_id'] for item in hanging},
                    {'req_priv_queued_stalled', 'req_priv_failed', 'req_priv_stale', 'req_priv_predated'},
                )
                return steps

            baseline = probe(cursor)
            conn = store.reader(db.parent)
            try:
                plans = [row[3] for sql in queries if sql.lstrip().startswith('SELECT')
                         for row in conn.execute('EXPLAIN QUERY PLAN ' + sql)]
            finally:
                conn.close()
            for index in ('requests_live', 'metrics_completed_at', 'metrics_cursor'):
                self.assertTrue(any(index in plan for plan in plans), plans)
            self.assertGreater(baseline, 0)
            writer = store.connect(db.parent)
            try:
                for kind in ('metrics', 'requests'):
                    writer.executemany("INSERT INTO records VALUES (?, ?, ?)", (
                        (kind, str(i), '{"instance":"old","state":"complete","recorded_at":1}')
                        for i in range(1000, 5000)
                    ))
                cursor = writer.execute("SELECT MAX(rowid) FROM records WHERE kind='metrics'").fetchone()[0]
                writer.commit()
            finally:
                writer.close()
            self.assertLess(probe(cursor), 2 * baseline)

    def test_find_scheduler_started_at_matches_runtime_root_and_falls_back_to_btime(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp)
            (proc_root / 'stat').write_text('cpu 0 0 0 0\nbtime 2000000\n', encoding='utf-8')

            def add_proc(pid: int, comm: str, cmdline: bytes, start_ticks: int) -> None:
                pdir = proc_root / str(pid)
                pdir.mkdir()
                (pdir / 'comm').write_text(comm + '\n', encoding='utf-8')
                (pdir / 'cmdline').write_bytes(cmdline)
                fields = ['S'] + ['0'] * 18 + [str(start_ticks), '0']
                (pdir / 'stat').write_text(f"{pid} ({comm}) {' '.join(fields)}\n", encoding='utf-8')

            # Matching production scheduler wrapped by python3
            add_proc(
                101,
                'cointos-schedul',
                b'/repo/.venv/bin/python3\x00/repo/.venv/bin/cointos-scheduler\x00serve\x00--root\x00/state/cointel\x00--port\x004212\x00',
                5000,
            )
            # Trial scheduler on another root must NOT suppress cointel checks
            add_proc(
                202,
                'cointos-schedul',
                b'/repo/.venv/bin/python3\x00/repo/.venv/bin/cointos-scheduler\x00serve\x00--root=/state/trial\x00--port\x004299\x00',
                9000,
            )
            # Shell command mentioning cointos-scheduler serve must NOT match
            add_proc(303, 'bash', b'/bin/bash\x00-c\x00grep cointos-scheduler serve\x00', 9500)
            # Non-serve subcommand must NOT match
            add_proc(404, 'cointos-schedul', b'/repo/.venv/bin/cointos-scheduler\x00status\x00', 9800)

            with patch.object(health_sidecar.os, 'sysconf', return_value=100):
                self.assertEqual(
                    self.real_find_scheduler_started_at(
                        Path('/state/cointel/state.sqlite3'), proc_root=proc_root,
                    ),
                    2000050.0,
                )
                self.assertEqual(
                    self.real_find_scheduler_started_at(
                        Path('/state/trial/state.sqlite3'), proc_root=proc_root,
                    ),
                    2000090.0,
                )
                # Unknown/unstarted root falls back to host btime
                self.assertEqual(
                    self.real_find_scheduler_started_at(
                        Path('/state/other/state.sqlite3'), proc_root=proc_root,
                    ),
                    2000000.0,
                )

    def test_hanging_requests_respects_scheduler_restart_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            conn.execute('CREATE INDEX events_kind ON events(kind, seq)')
            # Pre-reboot running request with last output right before reboot
            conn.execute("INSERT INTO records VALUES('requests','req_pre_run',?)", (json.dumps({
                'instance': 'inst_pre_run', 'state': 'running', 'admitted_at': 1000.0,
            }),))
            conn.execute("INSERT INTO events(owner, kind, body, at) VALUES('inst_pre_run', 'output', '{}', 1134.0)")
            # Pre-reboot queued request
            conn.execute("INSERT INTO records VALUES('requests','req_pre_q',?)", (json.dumps({
                'instance': 'inst_pre_q', 'state': 'queued', 'created_at': 1050.0,
            }),))
            # Pre-reboot request that recovers and emits post-restart output
            conn.execute("INSERT INTO records VALUES('requests','req_recovered',?)", (json.dumps({
                'instance': 'inst_recovered', 'state': 'running', 'admitted_at': 1000.0,
            }),))
            conn.execute("INSERT INTO events(owner, kind, body, at) VALUES('inst_recovered', 'output', '{}', 1750.0)")
            conn.commit()
            conn.close()

            sched_start = 1626.0
            # 5s after boot/restart: persisted pre-reboot requests get a full post-restart window
            self.assertEqual(
                health_sidecar.check_hanging_requests(
                    db, max_age_seconds=300.0, now=1631.0, scheduler_started_at=sched_start,
                ),
                [],
            )
            # 299s after restart: still within recovery window
            self.assertEqual(
                health_sidecar.check_hanging_requests(
                    db, max_age_seconds=300.0, now=1925.0, scheduler_started_at=sched_start,
                ),
                [],
            )
            # 305s after restart: unprogressed pre-reboot requests alert; recovered one stays clear
            hanging = health_sidecar.check_hanging_requests(
                db, max_age_seconds=300.0, now=1931.0, scheduler_started_at=sched_start,
            )
            self.assertEqual({item['request_id'] for item in hanging}, {'req_pre_run', 'req_pre_q'})
            # Once recovered request goes silent >= 300s after its post-restart output (1750 + 305), it alerts too
            hanging_late = health_sidecar.check_hanging_requests(
                db, max_age_seconds=300.0, now=2055.0, scheduler_started_at=sched_start,
            )
            self.assertEqual(
                {item['request_id'] for item in hanging_late},
                {'req_pre_run', 'req_pre_q', 'req_recovered'},
            )

    def test_hanging_requests_counts_live_native_step_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite3'
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))")
            conn.execute(
                'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, '
                'owner TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
            )
            conn.execute('CREATE INDEX events_owner ON events(owner, seq)')
            conn.execute('CREATE INDEX events_kind ON events(kind, seq)')
            # A steered input admitted into one long local turn: no event row of its
            # own, and the turn's last output is older than the alert window while a
            # 160k-token compaction prefill still advances live telemetry.
            conn.execute("INSERT INTO records VALUES('requests','req_steered',?)", (json.dumps({
                'instance': 'event_live', 'state': 'running', 'admitted_at': 1000.0,
            }),))
            conn.execute("INSERT INTO events(owner, kind, body, at) VALUES('event_live', 'output', '{}', 1250.0)")
            # A second instance whose retained request went silent with a frozen reading.
            conn.execute("INSERT INTO records VALUES('requests','req_frozen',?)", (json.dumps({
                'instance': 'event_frozen', 'state': 'running', 'admitted_at': 1000.0,
            }),))
            conn.commit()
            conn.close()

            # Live step after the request began -> the turn is executing, not hanging;
            # the instance with a frozen reading still alerts.
            hanging = health_sidecar.check_hanging_requests(
                db, max_age_seconds=300.0, now=1600.0,
                instance_activity={'event_live': 1550.0, 'event_frozen': 1200.0},
            )
            self.assertEqual({item['request_id'] for item in hanging}, {'req_frozen'})
            # A reading that predates the request is not progress for that request.
            hanging = health_sidecar.check_hanging_requests(
                db, max_age_seconds=300.0, now=1600.0,
                instance_activity={'event_live': 1200.0, 'event_frozen': 1200.0},
            )
            self.assertEqual({item['request_id'] for item in hanging}, {'req_steered', 'req_frozen'})
            # Without a telemetry reading the database-only decision is unchanged.
            hanging = health_sidecar.check_hanging_requests(db, max_age_seconds=300.0, now=1600.0)
            self.assertEqual({item['request_id'] for item in hanging}, {'req_steered', 'req_frozen'})

    def test_telemetry_instance_activity_reports_only_live_work(self):
        telemetry = {'instances': {
            'event_prefill': {'running': 1, 'queued': 1, 'updated_at': 1550.0, 'queued_at': 1400.0},
            'event_idle': {'running': 0, 'queued': 0, 'updated_at': 1590.0},
            'event_queued_only': {'running': 0, 'queued': 2, 'queued_at': 1500.0},
            'event_parked': {'running': 0, 'queued': 0},
            'event_bad': 'not-a-dict',
        }}
        self.assertEqual(
            health_sidecar.telemetry_instance_activity(telemetry),
            {'event_prefill': 1550.0, 'event_queued_only': 1500.0},
        )
        self.assertEqual(health_sidecar.telemetry_instance_activity(None), {})

    def test_run_probes_passes_scheduler_started_at_to_check_hanging_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), cooldown_seconds=0.0, dry_run=True)
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'find_scheduler_started_at', return_value=23456.0) as sched_mock, \
                 patch.object(health_sidecar, 'fetch_runtime_telemetry', return_value=None) as telemetry_mock, \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]) as hang_mock, \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}):
                self.assertEqual(sidecar.run_probes(), [])
            sched_mock.assert_called_once_with(sidecar.runtime_db)
            self.assertEqual(hang_mock.call_count, 1)
            self.assertEqual(hang_mock.call_args.kwargs.get('scheduler_started_at'), 23456.0)
            self.assertEqual(hang_mock.call_args.kwargs.get('instance_activity'), {})
            self.assertEqual(telemetry_mock.call_count, 1)

    def test_check_stuck_deliveries_excludes_intentionally_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev_db = Path(tmp) / 'events.sqlite3'
            conn = sqlite3.connect(ev_db)
            conn.execute(
                'CREATE TABLE deliveries(id TEXT PRIMARY KEY, event TEXT, target TEXT, subscription TEXT, status TEXT, request TEXT, error TEXT)'
            )
            rows = [
                # Genuinely stuck deliveries (must be returned)
                ('d_null', 'e1', 'alpha', 's1', 'pending', None, None),
                ('d_err', 'e2', 'alpha', 's1', 'pending', None, 'connection refused'),
                ('d_reconciling', 'e3', 'alpha', 's1', 'pending', None, 'identity admission is still reconciling; delivery retained'),
                ('d_admitting', 'e4', '__interactive__', 's2', 'admitting', None, 'job is explicitly stopped; delivery retained'),
                ('d_uncertain', 'e5', 'alpha', 's1', 'uncertain', None, None),
                # Intentionally held pending deliveries (must be excluded)
                ('d_stopped', 'e6', '__interactive__', 's2', 'pending', None, 'job is explicitly stopped; delivery retained'),
                ('d_inactive', 'e7', 'beta', 's3', 'pending', None, 'identity is inactive; delivery retained'),
                ('d_paused_sched', 'e8', '__standalone__', 's4', 'pending', None, 'scheduled job is paused; delivery retained'),
                ('d_hold_sched', 'e9', 'beta', 's5', 'pending', None, 'identity hold prevents scheduled job admission'),
                ('d_hold_revive', 'e10', 'beta', 's6', 'pending', None, 'identity hold prevents job revival'),
                ('d_child_hold', 'e11', 'beta', 's7', 'pending', None, 'explicit child hold prevents revival; delivery retained'),
                # Completed (must be excluded)
                ('d_accepted', 'e12', 'alpha', 's1', 'accepted', None, None),
            ]
            conn.executemany('INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?, ?)', rows)
            conn.commit()
            conn.close()

            stuck = health_sidecar.check_stuck_deliveries(ev_db)
            stuck_ids = {item['id'] for item in stuck}
            self.assertEqual(stuck_ids, {'d_null', 'd_err', 'd_reconciling', 'd_admitting', 'd_uncertain'})

    def test_halogen_outage_alerts_without_consulting_clean_stop_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                scheduler_config=Path(tmp) / 'missing-scheduler.json',
                cointos_config=Path(tmp) / 'missing-cointos.json',
                cooldown_seconds=0.0,
                unresponsive_seconds=0.0,
                dry_run=True,
            )

            def _fake_probe(url, token=None, timeout=5.0):
                if url == health_sidecar.DEFAULT_HALOGEN_URL:
                    return False, '<urlopen error [Errno 111] Connection refused>'
                return True, 'HTTP 200'

            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', side_effect=_fake_probe), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])):
                # A clean stop cannot authorize indefinite outage suppression.
                with patch.object(health_sidecar.subprocess, 'run') as systemctl:
                    emitted = sidecar.run_probes()
                    self.assertEqual([(e['type'], e['target']) for e in emitted], [('service.unresponsive', 'halogen')])
                    systemctl.assert_not_called()

    def test_local_inference_probe_follows_scheduler_backend_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            sched_cfg = Path(tmp) / 'cointel.json'
            cointos_cfg = Path(tmp) / 'cointos.json'
            cointos_cfg.write_text(json.dumps({'default_local_backend': 'local'}), encoding='utf-8')
            sched_cfg.write_text(json.dumps({
                'default_backend': 'go',
                'backends': {
                    'go': {'location': 'hosted', 'url': 'https://example.invalid/v1', 'model': 'hosted-model'},
                    'local': {
                        'location': 'local',
                        'mode': 'step',
                        'adapter': 'cointos_scheduler.control_socket',
                        'model': 'Qwen3.8-Flash-Next-Halogen',
                        'url': 'http://127.0.0.1:8731',
                    },
                },
            }), encoding='utf-8')

            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                scheduler_config=sched_cfg,
                cointos_config=cointos_cfg,
                cooldown_seconds=0.0,
                unresponsive_seconds=0.0,
                dry_run=True,
            )

            # 1. With Halogen configured on :8731 and :8731 down -> alerts halogen.
            probed_urls = []

            def _fake_probe_halogen_down(url, token=None, timeout=5.0):
                probed_urls.append(url)
                if url == 'http://127.0.0.1:8731/health':
                    return False, '<urlopen error [Errno 111] Connection refused>'
                return True, 'HTTP 200'

            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', side_effect=_fake_probe_halogen_down), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_vmstat', return_value={}), \
                 patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={'halogen': [], 'top_rss_comms': []}), \
                 patch.object(health_sidecar, 'probe_halogen_control_info', return_value=None), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])):
                emitted = sidecar.run_probes()
                self.assertEqual([(e['type'], e['target']) for e in emitted], [('service.unresponsive', 'halogen')])
                self.assertIn('http://127.0.0.1:8731/health', probed_urls)
                self.assertIn('halogen', sidecar._unresponsive_since)

            # 2. Switch local backend to llama-server Qwen4 on :8732/v1.
            #    :8731 stays down, :8732/health is up -> no false halogen alert, stale timer cleared.
            sched_cfg.write_text(json.dumps({
                'default_backend': 'local',
                'backends': {
                    'local': {
                        'location': 'local',
                        'mode': 'request',
                        'model': 'Qwen4-35B-A3B-Q4_K_M',
                        'url': 'http://127.0.0.1:8732/v1',
                    },
                },
            }), encoding='utf-8')
            probed_urls.clear()

            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', side_effect=_fake_probe_halogen_down), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])):
                emitted = sidecar.run_probes()
                self.assertEqual(emitted, [])
                self.assertIn('http://127.0.0.1:8732/health', probed_urls)
                self.assertNotIn('http://127.0.0.1:8731/health', probed_urls)
                self.assertNotIn('halogen', sidecar._unresponsive_since)

            # 3. If :8732/health goes down or llama-server wedges in D-state,
            #    it emits critical local-inference alerts without Halogen /control probing.
            def _fake_probe_qwen_down(url, token=None, timeout=5.0):
                if url == 'http://127.0.0.1:8732/health':
                    return False, '<urlopen error [Errno 111] Connection refused>'
                return True, 'HTTP 200'

            def _fake_proc_state(substr):
                if substr == 'llama-server':
                    return [(4242, 'D', 'llama-server')]
                return []

            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', side_effect=_fake_probe_qwen_down), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', side_effect=_fake_proc_state), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=None), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'read_pressure_vmstat', return_value={}), \
                 patch.object(health_sidecar, 'read_halogen_kfd_snapshot', return_value={'halogen': [], 'top_rss_comms': []}), \
                 patch.object(health_sidecar, 'probe_halogen_control_info') as ctrl_probe, \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])), \
                 patch.object(health_sidecar.subprocess, 'run') as systemctl:
                emitted = sidecar.run_probes()
                self.assertEqual(
                    [(e['type'], e['target']) for e in emitted],
                    [('service.unresponsive', 'local-inference'), ('service.wedged', 'local-inference')],
                )
                self.assertEqual(emitted[0]['details']['url'], 'http://127.0.0.1:8732/health')
                ctrl_probe.assert_not_called()
                systemctl.assert_not_called()
                self.assertTrue(health_sidecar.is_critical_outage(
                    emitted[0]['type'], emitted[0]['target'], {}, emitted[0]['details'],
                ))

    def test_unconfigured_diagnostic_model_disables_sidecar_cleanly(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            missing_db = Path(tmp) / 'state.sqlite3'
            with patch.object(health_sidecar, 'DEFAULT_DIAG_MODEL', ''), \
                 patch.object(health_sidecar, 'DEFAULT_ESCALATION_MODEL', ''):
                self.assertEqual(
                    health_sidecar.diagnostic_candidates({'type': 'test'}, preferred=None, runtime_db=missing_db),
                    [],
                )
                with patch.object(sys, 'argv', ['health_sidecar']), \
                     patch.object(health_sidecar, 'HealthSidecar') as sidecar_cls, \
                     self.assertLogs(health_sidecar.LOG, level='WARNING') as logs:
                    health_sidecar.main()
                sidecar_cls.assert_not_called()
                self.assertTrue(any('disabled' in line and 'diagnostic_model' in line for line in logs.output))

    # --- Priority layers -------------------------------------------------

    def test_priority_tiers_are_ordered(self):
        self.assertEqual(health_sidecar.SEVERITY_CRITICAL, 'critical')
        self.assertEqual(health_sidecar.SEVERITY_HIGH, 'high')
        self.assertEqual(health_sidecar.SEVERITY_ADVISORY, 'advisory')
        self.assertGreater(
            health_sidecar.priority_rank(health_sidecar.SEVERITY_CRITICAL),
            health_sidecar.priority_rank(health_sidecar.SEVERITY_HIGH),
        )
        self.assertGreater(
            health_sidecar.priority_rank(health_sidecar.SEVERITY_HIGH),
            health_sidecar.priority_rank(health_sidecar.SEVERITY_ADVISORY),
        )

    @staticmethod
    def _make_identity_db(path, rows):
        conn = sqlite3.connect(path)
        conn.execute('CREATE TABLE objects(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
        conn.executemany('INSERT INTO objects VALUES (?, ?, ?)', rows)
        conn.commit()
        conn.close()

    def test_high_priority_identity_outage_is_elevated_to_critical(self):
        with tempfile.TemporaryDirectory() as tmp:
            events_db = Path(tmp) / 'cointos.sqlite3'
            self._make_identity_db(events_db, [
                ('identities', 'coin-weight', json.dumps({
                    'state': 'active', 'instance': 'identity:coin-weight',
                    'definition': {'weight': 750, 'name': 'heavy-coin'},
                })),
                ('identities', 'coin-priority', json.dumps({
                    'state': 'active', 'instance': 'identity:coin-priority',
                    'definition': {'priority': 500},
                })),
                ('identities', 'coin-low', json.dumps({
                    'state': 'active', 'instance': 'identity:coin-low',
                    'definition': {'weight': 100, 'priority': 10},
                })),
                ('identities', 'coin-deleted', json.dumps({
                    'state': 'deleted', 'instance': 'identity:coin-deleted',
                    'definition': {'weight': 900, 'name': 'gone'},
                })),
            ])
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp) / 'state',
                cooldown_seconds=0.0,
                dry_run=True,
                events_db=events_db,
                runtime_db=Path(tmp) / 'missing-scheduler.sqlite3',
            )
            with patch.object(sidecar, '_mirror_to_cointos'):
                weight_ev = sidecar.emit('service.unresponsive', 'coin-weight', 'high', 'coin down', {})
                priority_ev = sidecar.emit('service.unresponsive', 'coin-priority', 'high', 'coin down', {})
                alias_ev = sidecar.emit('service.unresponsive', 'heavy-coin', 'high', 'coin down', {})
                low_ev = sidecar.emit('service.unresponsive', 'coin-low', 'high', 'coin down', {})
                deleted_ev = sidecar.emit('service.unresponsive', 'coin-deleted', 'high', 'coin down', {})
                core_ev = sidecar.emit('service.down', 'cointos-scheduler', 'high', 'scheduler down', {})
                pipeline_ev = sidecar.emit('pipeline.delivery_stuck', 'coin-weight', 'high', 'stuck', {})
            self.assertEqual(weight_ev['severity'], 'critical')
            self.assertEqual(priority_ev['severity'], 'critical')
            self.assertEqual(alias_ev['severity'], 'critical')
            self.assertEqual(low_ev['severity'], 'high')
            self.assertEqual(deleted_ev['severity'], 'high')
            self.assertEqual(core_ev['severity'], 'critical')
            self.assertEqual(pipeline_ev['severity'], 'critical')

    def test_high_priority_identity_from_scheduler_instance_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime_db = Path(tmp) / 'scheduler.sqlite3'
            conn = sqlite3.connect(runtime_db)
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
            conn.execute('INSERT INTO records VALUES (?, ?, ?)', (
                'instances', 'identity:runtime-coin',
                json.dumps({'priority': 600, 'title': 'runtime coin'}),
            ))
            conn.commit()
            conn.close()
            identities = health_sidecar.high_priority_identities(
                Path(tmp) / 'absent.sqlite3', runtime_db,
            )
            self.assertIn('runtime-coin', identities)
            self.assertIn('identity:runtime-coin', identities)

    def test_critical_outage_bypasses_per_alert_and_global_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                cooldown_seconds=3600.0,
                global_spawn_cooldown_seconds=3600.0,
                dry_run=False,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            fake_proc = type('P', (), {'pid': 12345, 'returncode': None, 'poll': lambda self: None})()
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, '_stop_diag_scope'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=fake_proc) as popen:
                first = sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen down', {})
                self.assertEqual(first['severity'], 'critical')
                self.assertEqual(popen.call_count, 1)
                # Same key: no per-alert cooldown suppression, but no duplicate concurrent spawn
                again = sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen still down', {})
                self.assertIsNotNone(again)
                self.assertEqual(popen.call_count, 1)
                # Different critical key bypasses the global spawn cooldown entirely
                second = sidecar.emit('service.down', 'cointos', 'high', 'cointos down', {})
                self.assertEqual(second['severity'], 'critical')
                self.assertEqual(popen.call_count, 2)

    def test_critical_uses_one_emergency_slot_when_normal_slots_are_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                cooldown_seconds=3600.0,
                global_spawn_cooldown_seconds=3600.0,
                max_concurrent_agents=2,
                dry_run=False,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            live = type('P', (), {'pid': 1, 'returncode': None, 'poll': lambda self: None})()
            for key in ('busy-1', 'busy-2'):
                sidecar._active_agents[key] = live
                sidecar._active_severities[key] = 'high'
                sidecar._agent_started[key] = 0.0
            fake_proc = type('P', (), {'pid': 12345, 'returncode': None, 'poll': lambda self: None})()
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, '_stop_diag_scope'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=fake_proc) as popen:
                ev = sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen down', {})
                self.assertEqual(ev['severity'], 'critical')
                self.assertEqual(popen.call_count, 1)
                self.assertEqual(len(sidecar._active_agents), 3)
                # The emergency slot is already occupied by a critical diagnostic.
                sidecar.emit('service.unresponsive', 'cointos', 'high', 'cointos down', {})
                self.assertEqual(popen.call_count, 1)
                self.assertEqual(len(sidecar._active_agents), 3)

    def test_critical_crash_gets_minimal_anti_tight_loop_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                cooldown_seconds=3600.0,
                global_spawn_cooldown_seconds=3600.0,
                max_concurrent_agents=5,
                dry_run=False,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            crash_proc = type('P', (), {'pid': 12345, 'returncode': 1, 'poll': lambda self: 1})()
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, '_stop_diag_scope'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=crash_proc) as popen, \
                 patch.object(health_sidecar.time, 'time', return_value=1000.0):
                sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen down', {})
                self.assertEqual(popen.call_count, 1)
                sidecar._reap_agents()
                self.assertIn('service.unresponsive:halogen', sidecar._critical_crash_floor)
                # Immediately after the crash the floor blocks a tight respawn loop.
                sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen down again', {})
                self.assertEqual(popen.call_count, 1)
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, '_stop_diag_scope'), \
                 patch.object(health_sidecar.subprocess, 'Popen', return_value=crash_proc) as popen, \
                 patch.object(health_sidecar.time, 'time', return_value=1031.0):
                sidecar.emit('service.unresponsive', 'halogen', 'high', 'halogen down again', {})
                self.assertEqual(popen.call_count, 1)

    def test_advisory_alerts_keep_their_anti_spam_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                cooldown_seconds=60.0,
                dry_run=True,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            with patch.object(sidecar, '_mirror_to_cointos'):
                self.assertIsNotNone(sidecar.emit('inference.kv_cache_miss', 'local', 'high', 'miss', {}))
                self.assertIsNone(sidecar.emit('inference.kv_cache_miss', 'local', 'high', 'miss again', {}))
                self.assertIsNotNone(sidecar.emit('memory.high', 'host-swap', 'high', 'swap', {}))
                self.assertIsNone(sidecar.emit('memory.high', 'host-swap', 'high', 'swap again', {}))
            # Advisory events are never elevated even when targeting an identity.
            self.assertEqual(
                sidecar._effective_severity('inference.kv_cache_miss', 'coin-weight', 'high', {}),
                'high',
            )

    # --- Push-lag detection ----------------------------------------------

    @staticmethod
    def _make_push_dbs(tmp, *, after, lifecycle, extra_events=()):
        events_db = Path(tmp) / 'cointos-push.sqlite3'
        conn = sqlite3.connect(events_db)
        conn.execute('CREATE TABLE objects(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
        if after is not None:
            conn.execute(
                'INSERT INTO objects VALUES (?, ?, ?)',
                ('runtime_cursors', 'push', json.dumps({'after': after})),
            )
        conn.commit()
        conn.close()

        runtime_db = Path(tmp) / 'scheduler-push.sqlite3'
        conn = sqlite3.connect(runtime_db)
        conn.execute(
            'CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, '
            'kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL)'
        )
        for offset, (kind, at) in enumerate(lifecycle, start=1):
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst', kind, '{}', at),
            )
        for kind, at in extra_events:
            conn.execute(
                'INSERT INTO events(owner, kind, body, at) VALUES (?, ?, ?, ?)',
                ('inst', kind, '{}', at),
            )
        conn.commit()
        conn.close()
        return events_db, runtime_db

    def test_check_push_lag_counts_pending_lifecycle_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            lifecycle = [
                ('request.accepted', 1000.0),
                ('request.running', 1001.0),
                ('request.complete', 1002.0),
                ('daemon.ready', 1003.0),
                ('context.exhausted', 1004.0),
                ('request.running', 1005.0),
                ('request.complete', 1006.0),
            ]
            events_db, runtime_db = self._make_push_dbs(
                tmp, after=2, lifecycle=lifecycle,
                extra_events=(('output', 1007.0), ('chunk', 1008.0)),
            )
            state = health_sidecar.check_push_lag(events_db, runtime_db)
            self.assertIsNotNone(state)
            self.assertEqual(state['cursor_after'], 2)
            self.assertEqual(state['latest_seq'], 7)  # output/chunk are not lifecycle
            self.assertEqual(state['behind'], 5)
            self.assertEqual(state['context_exhausted']['seq'], 5)
            self.assertEqual(state['oldest_unprocessed_at'], 1002.0)

            # Missing cursor is unknown, not healthy-and-alerting.
            other = Path(tmp) / 'other'
            other.mkdir()
            events_db2, runtime_db2 = self._make_push_dbs(
                other, after=None, lifecycle=lifecycle,
            )
            self.assertIsNone(health_sidecar.check_push_lag(events_db2, runtime_db2))

    def test_push_lag_does_not_count_sparse_non_lifecycle_sequences(self):
        with tempfile.TemporaryDirectory() as tmp:
            events_db, runtime_db = self._make_push_dbs(
                tmp, after=1, lifecycle=[('request.running', 1000.0)],
                extra_events=[('chunk', 1001.0)] * 193 + [
                    ('request.accepted', 1060.0), ('request.running', 1060.1),
                    ('request.accepted', 1061.0), ('request.running', 1061.1),
                ],
            )
            state = health_sidecar.check_push_lag(events_db, runtime_db)
            self.assertEqual(state['latest_seq'] - state['cursor_after'], 197)
            self.assertEqual(state['behind'], 4)
            self.assertEqual(state['oldest_unprocessed_at'], 1060.0)
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            # Even an old sustain timer must not turn four pending facts into >5.
            sidecar._push_lag_since = 1000.0
            with patch.object(health_sidecar, 'check_push_lag', return_value=state):
                self.assertIsNone(sidecar.check_push_lag_now(now=1064.0))

    def test_push_lag_ages_current_backlog_not_replaced_backlog(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            snapshot = {
                'cursor_after': 1, 'latest_seq': 9, 'behind': 8,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': None,
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                self.assertIsNone(sidecar.check_push_lag_now(now=1000.0))
                # The cursor has made progress and the oldest current fact is 4s old.
                snapshot.update(cursor_after=200, latest_seq=208, oldest_unprocessed_at=1060.0)
                self.assertIsNone(sidecar.check_push_lag_now(now=1064.0))
                ev = sidecar.check_push_lag_now(now=1121.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['details']['elapsed_seconds'], 61.0)

    def test_push_lag_ages_current_exhaustion_not_previous_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            snapshot = {
                'cursor_after': 1, 'latest_seq': 2, 'behind': 1,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': {'seq': 2, 'at': 1000.0},
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                self.assertIsNone(sidecar.check_push_lag_now(now=1000.0))
                snapshot.update(cursor_after=2, latest_seq=3, oldest_unprocessed_at=1030.0,
                                context_exhausted={'seq': 3, 'at': 1030.0})
                self.assertIsNone(sidecar.check_push_lag_now(now=1031.0))
                ev = sidecar.check_push_lag_now(now=1061.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['details']['elapsed_seconds'], 31.0)

    def test_push_lag_requires_sixty_seconds_before_critical_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp), cooldown_seconds=3600.0, dry_run=True,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            snapshot = {
                'cursor_after': 10, 'latest_seq': 20, 'behind': 10,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': None,
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                self.assertIsNone(sidecar.check_push_lag_now(now=1000.0))
                self.assertIsNone(sidecar.check_push_lag_now(now=1059.0))
                ev = sidecar.check_push_lag_now(now=1061.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['type'], 'pipeline.push_lag')
            self.assertEqual(ev['severity'], 'critical')
            self.assertEqual(ev['details']['behind'], 10)
            self.assertGreaterEqual(ev['details']['elapsed_seconds'], 60.0)
            with patch.object(health_sidecar, 'check_push_lag', return_value=None):
                self.assertIsNone(sidecar.check_push_lag_now(now=1062.0))
            self.assertIsNone(sidecar._push_lag_since)

    def test_push_lag_context_exhausted_alerts_after_thirty_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp), cooldown_seconds=3600.0, dry_run=True,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            snapshot = {
                'cursor_after': 10, 'latest_seq': 11, 'behind': 1,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': {'seq': 11, 'at': 1000.0},
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                self.assertIsNone(sidecar.check_push_lag_now(now=1000.0))
                self.assertIsNone(sidecar.check_push_lag_now(now=1029.0))
                ev = sidecar.check_push_lag_now(now=1031.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['type'], 'pipeline.push_lag')
            self.assertEqual(ev['severity'], 'critical')
            self.assertEqual(ev['details']['context_exhausted'], {'seq': 11, 'at': 1000.0})
            self.assertGreaterEqual(ev['details']['elapsed_seconds'], 30.0)

    def test_push_lag_detects_old_backlog_on_first_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            snapshot = {
                'cursor_after': 1, 'latest_seq': 9, 'behind': 8,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': {'seq': 2, 'at': 1000.0},
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                ev = sidecar.check_push_lag_now(now=1061.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['details']['elapsed_seconds'], 61.0)
            self.assertIn('8 lifecycle events', ev['summary'])
            self.assertIn('context.exhausted unprocessed', ev['summary'])

    def test_push_lag_uses_observed_duration_without_durable_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(state_dir=Path(tmp), dry_run=True)
            snapshot = {
                'cursor_after': 1, 'latest_seq': 9, 'behind': 8,
                'max_behind': 5, 'oldest_unprocessed_at': None,
                'context_exhausted': None,
            }
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                self.assertIsNone(sidecar.check_push_lag_now(now=1000.0))
                ev = sidecar.check_push_lag_now(now=1061.0)
            self.assertIsNotNone(ev)
            self.assertEqual(ev['details']['elapsed_seconds'], 61.0)

    def test_run_probes_includes_sustained_push_lag(self):
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp), cooldown_seconds=0.0, dry_run=True,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            snapshot = {
                'cursor_after': 1, 'latest_seq': 9, 'behind': 8,
                'max_behind': 5, 'oldest_unprocessed_at': 1000.0,
                'context_exhausted': None,
            }
            sidecar._push_lag_since = health_sidecar.time.time() - 61.0
            with patch.object(sidecar, '_mirror_to_cointos'), \
                 patch.object(health_sidecar, 'probe_http', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'flex_events_pipeline', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'find_process_rss_mb', return_value=[]), \
                 patch.object(health_sidecar, 'find_process_state', return_value=[]), \
                 patch.object(health_sidecar, 'check_stuck_deliveries', return_value=[]), \
                 patch.object(health_sidecar, 'check_hanging_requests', return_value=[]), \
                 patch.object(health_sidecar, 'check_runtime_push_status', return_value=(True, 'ok')), \
                 patch.object(health_sidecar, 'read_meminfo', return_value={}), \
                 patch.object(health_sidecar, 'check_stalled_inference', return_value=[]), \
                 patch.object(health_sidecar, 'check_kv_cache_misses', return_value=(0, [])), \
                 patch.object(health_sidecar, 'check_push_lag', return_value=snapshot):
                emitted = sidecar.run_probes()
            self.assertEqual([(e['type'], e['severity']) for e in emitted],
                             [('pipeline.push_lag', 'critical')])

    def test_match_journal_line_ignores_sidecar_self_echo(self):
        real_line = (
            'Dec 02 14:00:59 halomit agent-inference-halogen[1204489]: '
            'halogen: the engine has not answered PING for 45s: '
            'the kernel is compacting host memory (compact_stall +1860 since the last probe).'
        )
        self.assertEqual(
            health_sidecar.match_journal_line(real_line),
            ('inference.compaction_storm', 'halogen', 'high'),
        )
        wedge_line = (
            'Dec 02 22:50:56 halomit agent-inference-halogen[216669]: '
            'halogen: the engine has not answered PING for 45s '
            '(engine state R, no compaction in progress)'
        )
        self.assertEqual(
            health_sidecar.match_journal_line(wedge_line),
            ('inference.engine_wedge', 'halogen', 'high'),
        )
        self_emit = (
            'Dec 02 14:01:00 halomit python[3731803]: 2026-12-02 14:01:00 '
            'WARNING cointos-health-sidecar: EMIT health_ed15e22c078c4202a99d1892 '
            '[inference.compaction_storm/halogen]: halogen: ' + real_line
        )
        self.assertIsNone(health_sidecar.match_journal_line(self_emit))
        diag_scope = (
            'Dec 02 14:01:00 halomit systemd[2829]: Started '
            'cointos-health-diag-health_abc.scope - /home/david/.local/bin/opencode '
            'run "CointOS Health Sidecar alert (inference.model_reloaded): checkpoint: pinned "'
        )
        self.assertIsNone(health_sidecar.match_journal_line(diag_scope))

    def test_high_priority_identities_projects_without_loading_large_histories(self):
        import tracemalloc

        with tempfile.TemporaryDirectory() as tmp:
            runtime_db = Path(tmp) / 'scheduler.sqlite3'
            conn = sqlite3.connect(runtime_db)
            conn.execute('PRAGMA synchronous = OFF')
            conn.execute('PRAGMA journal_mode = MEMORY')
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
            big_history = 'x' * (1024 * 1024)
            rows = [
                ('instances', 'identity:big-coin', json.dumps({
                    'state': 'active',
                    'instance': 'inst-big',
                    'title': 'Big Coin',
                    'definition': {'priority': 700, 'name': 'big-name', 'title': 'Big Def'},
                    'history': [big_history],
                })),
                ('instances', 'event_low_bool', json.dumps({
                    'state': 'active',
                    'weight': True,
                    'priority': True,
                    'history': [big_history],
                })),
                ('instances', 'identity:stopped-coin', json.dumps({
                    'state': 'stopped',
                    'priority': 900,
                    'history': [big_history],
                })),
                ('instances', 'event_corrupt', '{not valid json'),
            ]
            conn.executemany('INSERT INTO records VALUES (?, ?, ?)', rows)
            conn.commit()
            conn.close()

            tracemalloc.start()
            try:
                tracemalloc.reset_peak()
                identities = health_sidecar.high_priority_identities(
                    Path(tmp) / 'absent.sqlite3', runtime_db,
                )
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()

            self.assertLess(peak, 512 * 1024)
            self.assertIn('big-coin', identities)
            self.assertIn('identity:big-coin', identities)
            self.assertIn('inst-big', identities)
            self.assertIn('big-name', identities)
            self.assertIn('Big Def', identities)
            self.assertIn('Big Coin', identities)
            self.assertNotIn('event_low_bool', identities)
            self.assertNotIn('stopped-coin', identities)
            self.assertNotIn('event_corrupt', identities)

    def test_hanging_requests_and_parked_instances_project_without_loading_large_blobs(self):
        import tracemalloc

        with tempfile.TemporaryDirectory() as tmp:
            runtime_db = Path(tmp) / 'scheduler.sqlite3'
            conn = sqlite3.connect(runtime_db)
            conn.execute('PRAGMA synchronous = OFF')
            conn.execute('PRAGMA journal_mode = MEMORY')
            conn.execute('CREATE TABLE records(kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
            conn.execute('CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, kind TEXT, body TEXT, at REAL)')
            big_blob = 'y' * (1024 * 1024)
            conn.executemany('INSERT INTO records VALUES (?, ?, ?)', [
                ('instances', 'inst-waiting', json.dumps({
                    'state': 'active',
                    'blocking_wait': True,
                    'awaiting_event': True,
                    'wait_after_requests': ['req-wait'],
                    'history': [big_blob],
                })),
                ('instances', 'inst-int-bool', json.dumps({
                    'state': 'active',
                    'blocking_wait': 1,
                    'awaiting_event': 1,
                    'wait_after_requests': ['req-int'],
                    'history': [big_blob],
                })),
                ('instances', 'inst-paused', json.dumps({
                    'state': 'paused',
                    'history': [big_blob],
                })),
                ('requests', 'req-wait', json.dumps({
                    'state': 'running', 'instance': 'inst-waiting', 'started_at': 100.0, 'payload': big_blob,
                })),
                ('requests', 'req-int', json.dumps({
                    'state': 'running', 'instance': 'inst-int-bool', 'started_at': 100.0, 'payload': big_blob,
                })),
                ('requests', 'req-paused', json.dumps({
                    'state': 'running', 'instance': 'inst-paused', 'started_at': 100.0, 'payload': big_blob,
                })),
                ('requests', 'req-corrupt', '{bad json'),
            ])
            conn.commit()
            conn.close()

            tracemalloc.start()
            try:
                tracemalloc.reset_peak()
                hanging = health_sidecar.check_hanging_requests(runtime_db, max_age_seconds=300.0, now=1000.0)
                parked = health_sidecar.parked_instances(runtime_db, {'inst-waiting', 'inst-paused'})
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()

            self.assertLess(peak, 512 * 1024)
            self.assertEqual([h['request_id'] for h in hanging], ['req-int'])
            self.assertEqual(parked, {'inst-paused'})

    def test_high_priority_targets_serializes_concurrent_cache_refresh(self):
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            sidecar = health_sidecar.HealthSidecar(
                state_dir=Path(tmp),
                dry_run=True,
                events_db=Path(tmp) / 'absent.sqlite3',
                runtime_db=Path(tmp) / 'absent-runtime.sqlite3',
            )
            calls = 0
            entered = threading.Event()
            release = threading.Event()

            def slow_load(*_args, **_kwargs):
                nonlocal calls
                calls += 1
                entered.set()
                release.wait(timeout=2.0)
                return {'coin-a': {'id': 'coin-a', 'weight': 100.0, 'priority': 500, 'state': 'active'}}

            results: list[dict] = []
            with patch.object(health_sidecar, 'high_priority_identities', side_effect=slow_load):
                t1 = threading.Thread(target=lambda: results.append(sidecar._high_priority_targets(now=1000.0)))
                t2 = threading.Thread(target=lambda: results.append(sidecar._high_priority_targets(now=1000.5)))
                t1.start()
                self.assertTrue(entered.wait(timeout=2.0))
                t2.start()
                health_sidecar.time.sleep(0.05)
                release.set()
                t1.join(timeout=2.0)
                t2.join(timeout=2.0)

            self.assertEqual(calls, 1)
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0], results[1])


if __name__ == '__main__':
    unittest.main()
