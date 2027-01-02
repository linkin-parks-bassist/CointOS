"""Generated scripted-provider tests for cointos_scheduler.worker recovery and reconciliation.

No GPU or real OpenCode binary required: exercises every handoff, boot failure,
crash/restart, idle/queued mismatch, and user-hold boundary directly.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from cointos_scheduler import store, worker


def _setup_instance(root, ident, *, state='idle', lifetime='persistent', privacy=None, poll_seconds=0.01):
    root = store.initialize(root)
    work_dir = root.parent / 'work'
    work_dir.mkdir(exist_ok=True)
    config = {
        'poll_seconds': poll_seconds,
        'max_retry_seconds': 0.08,
        'backends': {
            'local': {
                'mode': 'request',
                'location': 'local',
                'model': 'scripted-local',
                'url': 'http://127.0.0.1:1/v1',
            }
        },
    }
    store.atomic_json(root / 'controller.json', {'url': 'http://127.0.0.1:1', 'config': config})
    inst = {
        'id': ident,
        'backend': 'local',
        'state': state,
        'lifetime': lifetime,
        'generation': 0,
        'session': 'ses_' + ident,
        'station': {'directory': str(work_dir), 'tools': ['read']},
        'compaction': True,
        'created_at': time.time(),
    }
    if privacy is not None:
        inst['privacy'] = privacy
    with store.transaction(root) as db:
        store.put(db, 'instances', ident, inst)
    inst_dir = root / 'instances' / ident
    inst_dir.mkdir(parents=True, exist_ok=True)
    (inst_dir / 'password').write_text('scripted-pw')
    return root, inst


def _add_request(root, ident, req_id, text, *, state='queued', mode='inject', recovery=False):
    rec = {
        'id': req_id,
        'instance': ident,
        'text': text,
        'mode': mode,
        'state': state,
        'created_at': time.time(),
    }
    if recovery:
        rec['recovery'] = True
    with store.transaction(root) as db:
        store.put(db, 'requests', req_id, rec)
    return rec


def _make_proc(stop_when):
    proc = MagicMock()
    proc.pid = 42424
    proc.poll.side_effect = lambda: 0 if stop_when() else None
    return proc


class WorkerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='worker-recovery-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self._old_url = os.environ.get('COINTOS_SCHEDULER_URL')
        self._old_tok = os.environ.get('COINTOS_SCHEDULER_INSTANCE_TOKEN')
        os.environ['COINTOS_SCHEDULER_URL'] = 'http://127.0.0.1:1'
        os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = 'scripted-token'
        self.addCleanup(self._restore_env)
        # Generated native fixture implements the SSE handshake; real-native regression
        # separately exercises this protocol against an actual scripted provider.
        def event_stream(request, **kwargs):
            with contextlib.closing(store.connect(self.root)) as db:
                instances=store.all_records(db,'instances')
            session=instances[0]['session'] if instances else ''
            events = ({'type': 'server.connected'},
                      {'type': 'session.execution.succeeded', 'data': {'sessionID': session}})
            return io.BytesIO(''.join('data: ' + json.dumps(event) + '\n\n' for event in events).encode())
        stream_patch=patch('cointos_scheduler.worker.urllib.request.urlopen',side_effect=event_stream)
        stream_patch.start();self.addCleanup(stream_patch.stop)
        # These are fake Popen objects, not physical PIDs. Real stubborn-process
        # teardown is qualified separately by test_process_shutdown.
        def close_fixture(_pid,*,process,**kwargs):
            process.terminate();process.wait()
        stop_patch=patch.object(worker.processes,'stop',side_effect=close_fixture)
        stop_patch.start();self.addCleanup(stop_patch.stop)

    def test_provider_model_rejection_blocks_retry_and_emits_failure(self):
        root, inst = _setup_instance(self.root, 'rejected')
        _add_request(root, 'rejected', 'req-1', 'Generated public fixture')
        messages = []
        prompts = []

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            if action.endswith('/prompt'):
                prompts.append(body)
                messages.extend([{'id': body['id'], 'type': 'user'},
                                 {'type': 'assistant', 'error': 'Model unavailable: fixture', 'finish': 'error'}])
            if action.endswith('/export'):
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: False), 'http://127.0.0.1:9992', {})), patch('cointos_scheduler.worker.native', side_effect=fake_native), patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'rejected')
        with store.connect(root) as db:
            assert store.require(db, 'instances', 'rejected')['inference_blocked']
            assert store.require(db, 'requests', 'req-1')['state'] == 'failed'
            assert any(e['kind'] == 'inference.failed' for e in store.events(db, owner='rejected'))
        assert len(prompts) == 1

    def test_deliberate_native_abort_is_not_an_inference_failure(self):
        root, inst = _setup_instance(self.root, 'aborted')
        _add_request(root, 'aborted', 'req-1', 'Generated public fixture')
        messages = []
        prompts = []
        synthetics = []
        done = False

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                prompts.append(body)
                messages.append({'id': body['id'], 'type': 'user'})
                messages.append({'type': 'assistant', 'finish': 'abort',
                                 'error': {'type': 'aborted', 'message': 'Step interrupted'}})
                return {}
            if action.endswith('/synthetic'):
                synthetics.append(body)
                messages.append({'type': 'assistant', 'finish': 'stop',
                                 'content': [{'type': 'text', 'text': 'recovered answer'}]})
                return {}
            if action.endswith('/export'):
                if any(m.get('finish') == 'stop' for m in messages):
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: done), 'http://127.0.0.1:9994', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'aborted')
        with contextlib.closing(store.connect(root)) as db:
            events = store.events(db, 'aborted')
            assert store.require(db, 'requests', 'req-1')['state'] == 'complete'
            assert not [e for e in events if e['kind'] == 'inference.failed']
            assert not [e for e in events if e['kind'] == 'native.error']
            backend = store.get(db, 'backend_health', 'local')
            assert backend is None or backend.get('available') is not False
        assert prompts
        assert synthetics

    def _restore_env(self):
        if self._old_url is None:
            os.environ.pop('COINTOS_SCHEDULER_URL', None)
        else:
            os.environ['COINTOS_SCHEDULER_URL'] = self._old_url
        if self._old_tok is None:
            os.environ.pop('COINTOS_SCHEDULER_INSTANCE_TOKEN', None)
        else:
            os.environ['COINTOS_SCHEDULER_INSTANCE_TOKEN'] = self._old_tok

    def test_daemon_boot_failures_stop_at_the_crash_limit(self):
        root, inst = _setup_instance(self.root, 'boot-retry')
        _add_request(root, 'boot-retry', 'req-1', 'Do durable work')

        launch_calls = 0
        done = False
        messages = []

        def fake_launch(directory, instance, config, url, cred):
            nonlocal launch_calls
            launch_calls += 1
            if launch_calls <= 3:
                raise RuntimeError(f'transient boot failure #{launch_calls}')
            return _make_proc(lambda: done), 'http://127.0.0.1:9991', {}

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                messages.append({'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'ok'}]})
                return {}
            if action.endswith('/wait'):
                return {}
            if action.endswith('/export'):
                if messages:
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', side_effect=fake_launch),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'boot-retry')

        self.assertEqual(launch_calls, 3)
        with contextlib.closing(store.connect(root)) as db:
            final_inst = store.require(db, 'instances', 'boot-retry')
            final_req = store.require(db, 'requests', 'req-1')
            events = store.events(db, 'boot-retry')
        self.assertEqual(final_inst['state'], 'failed')
        self.assertTrue(final_inst['worker_recovery']['blocked'])
        self.assertEqual(final_req['state'], 'queued')
        self.assertEqual(len([e for e in events if e['kind']=='daemon.crash_loop']),1)
        failed_events = [e for e in events if e['kind'] == 'daemon.failed']
        self.assertEqual(len(failed_events), 3)
        self.assertEqual([e['data']['retrying'] for e in failed_events],[True,True,False])
        # Paced exponential backoff: retry_in increases across failures.
        retries = [e['data']['retry_in'] for e in failed_events]
        self.assertLess(retries[0], retries[1])
        self.assertLess(retries[1], retries[2])

    def test_daemon_boot_failure_respects_explicit_user_stop(self):
        root, _ = _setup_instance(self.root, 'boot-stop', poll_seconds=0.01)
        _add_request(root, 'boot-stop', 'req-1', 'Queued work')
        attempts = 0

        def fake_launch(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                with store.transaction(root) as db:
                    inst = store.require(db, 'instances', 'boot-stop')
                    inst['state'] = 'stopped'
                    store.put(db, 'instances', 'boot-stop', inst)
            raise RuntimeError('permanent outage')

        with patch('cointos_scheduler.worker.launch', side_effect=fake_launch):
            worker.work(root, 'boot-stop')

        self.assertEqual(attempts, 2)
        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'instances', 'boot-stop')['state'], 'stopped')

    def test_startup_recovers_preexisting_failed_instance_state(self):
        root, inst = _setup_instance(self.root, 'was-failed', state='failed')
        _add_request(root, 'was-failed', 'req-1', 'Work stranded by failed state')
        done = False
        messages = []

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/export'):
                if messages:
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: done), 'http://127.0.0.1:9992', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'was-failed')

        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'instances', 'was-failed')['state'], 'idle')
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')

    def test_transient_error_after_tool_call_auto_recovers_via_synthetic_and_advances_queue(self):
        root, inst = _setup_instance(self.root, 'tool-recover', poll_seconds=0.01)
        _add_request(root, 'tool-recover', 'req-1', 'Run tool and answer', mode='queue')
        _add_request(root, 'tool-recover', 'req-2', 'Follow-up question', mode='queue')

        prompts = []
        synthetics = []
        messages = []
        done = False
        req1_attempts = 0

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done, req1_attempts
            if action.endswith('/prompt'):
                prompts.append(body)
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                if body['text'] == 'Run tool and answer':
                    req1_attempts += 1
                    # Completed tool effect followed by transient upstream 502 error.
                    messages.append({'type': 'assistant', 'finish': 'tool-calls', 'tool_calls': [{'id': 'call_1'}]})
                    messages.append({'type': 'tool', 'tool_call_id': 'call_1', 'content': 'completed effect'})
                    messages.append({'type': 'assistant', 'finish': 'error', 'error': {'message': 'HTTP 502 Bad Gateway'}})
                else:
                    messages.append({'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'follow-up done'}]})
                return {}
            if action.endswith('/synthetic'):
                synthetics.append(body)
                # Resume preserves prior tool effect and completes cleanly.
                messages.append({'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'recovered answer'}]})
                return {}
            if action.endswith('/wait'):
                return {}
            if action.endswith('/export'):
                if any(m.get('text') == 'Follow-up question' for m in messages):
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: done), 'http://127.0.0.1:9993', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'tool-recover')

        # req-1 was sent via /prompt ONCE (no duplicate user message or re-executed tool),
        # resumed via /synthetic ONCE, and req-2 ran right after!
        self.assertEqual([p['text'] for p in prompts], ['Run tool and answer', 'Follow-up question'])
        self.assertEqual(len(synthetics), 1)
        self.assertTrue(synthetics[0]['resume'])
        with contextlib.closing(store.connect(root)) as db:
            r1 = store.require(db, 'requests', 'req-1')
            r2 = store.require(db, 'requests', 'req-2')
            events = store.events(db, 'tool-recover')
        self.assertEqual(r1['state'], 'complete')
        self.assertEqual(r2['state'], 'complete')
        interrupted_ev = [e for e in events if e['kind'] == 'request.interrupted' and e['data']['id'] == 'req-1']
        self.assertEqual(len(interrupted_ev), 1)
        self.assertTrue(interrupted_ev[0]['data']['retrying'])

    def test_steer_ack_without_native_input_recovers_only_missing_prompt(self):
        self._exercise_steer('missing')

    def test_late_native_input_is_not_replayed(self):
        self._exercise_steer('late')

    def test_missing_steer_after_resubmission_surfaces_failure(self):
        self._exercise_steer('absent')

    def _exercise_steer(self, outcome):
        root, inst = _setup_instance(self.root, 'lost-steer', lifetime='job')
        _add_request(root, 'lost-steer', 'first', 'Initial prompt')
        _add_request(root, 'lost-steer', 'next', 'Next fragment')
        messages, prompts = [], []

        def fake_native(url, pw, action, body=None, **kwargs):
            if action.endswith('/prompt'):
                prompts.append((body['id'], body.get('delivery')))
                if body.get('delivery') != 'steer' and (outcome != 'absent' or len(prompts) == 1):
                    messages.extend([{'type': 'user', 'id': body['id']},
                                     {'type': 'assistant', 'finish': 'stop'}])
            if action.endswith('/export'):
                snapshot = list(messages)
                if outcome == 'late' and len(prompts) == 2 and len(messages) == 2:
                    messages.extend([{'type': 'user', 'id': prompts[-1][0]},
                                     {'type': 'assistant', 'finish': 'stop'}])
                return {'data': {'info': {'id': inst['session']}, 'messages': snapshot}}
            return {}

        with patch.object(worker, 'launch', return_value=(_make_proc(lambda: False), 'http://127.0.0.1:9994', {})), \
                patch.object(worker, 'native', side_effect=fake_native), patch.object(worker, 'observe'):
            worker.work(root, 'lost-steer')
        first, second = map(worker.request_message_id, ('first', 'next'))
        expected = [(first, None), (second, 'steer')]
        if outcome != 'late':
            expected.append((second, None))
        self.assertEqual(prompts, expected)
        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'first')['state'], 'complete')
            expected_state = 'failed' if outcome == 'absent' else 'complete'
            self.assertEqual(store.require(db, 'requests', 'next')['state'], expected_state)

    def test_restart_requeue_emits_explicit_lifecycle_fact(self):
        root, inst = _setup_instance(self.root, 'restart-requeue', poll_seconds=0.01)
        _add_request(root, 'restart-requeue', 'req-1', 'Severed in-flight turn', state='running')
        prompts = []
        messages = []
        done = False

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                prompts.append(body)
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/export'):
                if messages:
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: done), 'http://127.0.0.1:9994', {})), \
                patch('cointos_scheduler.worker.native', side_effect=fake_native), \
                patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'restart-requeue')

        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')
            events = [e for e in store.events(db, 'restart-requeue') if e['kind'] == 'request.requeued']
        self.assertEqual(len(events), 1)
        data = events[0]['data']
        self.assertEqual(data['id'], 'req-1')
        self.assertEqual(data['request'], 'req-1')
        self.assertEqual(data['previous_request'], 'req-1')
        self.assertEqual(data['previous_execution'], 'restart-requeue')
        self.assertEqual(data['cause'], 'scheduler_restart')
        self.assertEqual(data['reason'], 'scheduler_restart')
        self.assertEqual(len(prompts), 1)

    def test_controller_startup_requeues_severed_requests_with_explicit_cause(self):
        from cointos_scheduler import service
        root, inst = _setup_instance(self.root, 'severed-turn', poll_seconds=0.01)
        _add_request(root, 'severed-turn', 'req-1', 'In-flight turn severed by restart', state='running')
        requeued = service.requeue_severed_on_restart(root)
        self.assertEqual(requeued, ['req-1'])
        with contextlib.closing(store.connect(root)) as db:
            request = store.require(db, 'requests', 'req-1')
            events = [e for e in store.events(db, 'severed-turn') if e['kind'] == 'request.requeued']
        self.assertEqual((request['state'], request['recovery']), ('interrupted', True))
        self.assertEqual(len(events), 1)
        data = events[0]['data']
        self.assertEqual(data['previous_request'], 'req-1')
        self.assertEqual(data['previous_execution'], 'severed-turn')
        self.assertEqual(data['cause'], 'scheduler_restart')
        self.assertTrue(data['reason'])

    def test_restart_with_running_request_missing_from_native_sends_prompt_not_synthetic(self):
        root, inst = _setup_instance(self.root, 'crash-before-prompt', poll_seconds=0.01)
        # Worker previously crashed after marking req-1 running, before /prompt reached OpenCode.
        _add_request(root, 'crash-before-prompt', 'req-1', 'Never reached native', state='running')

        prompts = []
        synthetics = []
        messages = []
        done = False

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                prompts.append(body)
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/synthetic'):
                synthetics.append(body)
                return {}
            if action.endswith('/export'):
                if messages:
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: done), 'http://127.0.0.1:9994', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'crash-before-prompt')

        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]['text'], 'Never reached native')
        self.assertEqual(len(synthetics), 0)
        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')

    def test_restart_with_already_completed_native_turn_reconciles_without_reexecution(self):
        root, inst = _setup_instance(self.root, 'crash-after-done', lifetime='job', poll_seconds=0.01)
        _add_request(root, 'crash-after-done', 'req-1', 'Already finished in OpenCode', state='running')

        prompts = []
        synthetics = []
        waits = []
        native_messages = [
            {'id': worker.request_message_id('req-1'), 'type': 'user', 'text': 'Already finished in OpenCode'},
            {'type': 'assistant', 'finish': 'stop', 'content': [{'type': 'text', 'text': 'done before crash'}]},
        ]

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            if action.endswith('/prompt'):
                prompts.append(body)
            elif action.endswith('/synthetic'):
                synthetics.append(body)
            elif action.endswith('/wait'):
                waits.append(body)
            elif action.endswith('/export'):
                return {'data': {'info': {'id': inst['session']}, 'messages': list(native_messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: False), 'http://127.0.0.1:9995', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'crash-after-done')

        self.assertEqual(prompts, [])
        self.assertEqual(synthetics, [])
        self.assertEqual(waits, [])
        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')
            self.assertEqual(store.require(db, 'instances', 'crash-after-done')['state'], 'complete')
            self.assertTrue(any(e['kind'] == 'instance.complete' for e in store.events(db, 'crash-after-done')))

    def test_nonzero_server_crash_mid_turn_relaunches_and_completes(self):
        root, inst = _setup_instance(self.root, 'server-crash', poll_seconds=0.01)
        _add_request(root, 'server-crash', 'req-1', 'Survive server SIGKILL')

        launch_count = 0
        crashed = False
        done = False
        messages = []

        def fake_launch(*args, **kwargs):
            nonlocal launch_count
            launch_count += 1
            if launch_count == 1:
                proc = MagicMock()
                proc.pid = 11111
                proc.poll.side_effect = lambda: -9 if crashed else None
                return proc, 'http://127.0.0.1:9996', {}
            return _make_proc(lambda: done), 'http://127.0.0.1:9997', {}

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal crashed, done
            if action.endswith('/prompt'):
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                return {}
            if action.endswith('/wait'):
                if launch_count == 1:
                    crashed = True
                    raise OSError('connection reset by peer')
                return {}
            if action.endswith('/synthetic'):
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/export'):
                if any(m.get('type') == 'assistant' and m.get('finish') == 'stop' for m in messages):
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', side_effect=fake_launch),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'server-crash')

        self.assertEqual(launch_count, 2)
        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')
            self.assertEqual(store.require(db, 'instances', 'server-crash')['state'], 'idle')
            self.assertTrue(any(e['kind'] == 'daemon.failed' and e['data'].get('retrying') for e in store.events(db, 'server-crash')))

    def test_explicit_pause_hold_blocks_recovery_and_injection_until_unpaused(self):
        root, inst = _setup_instance(self.root, 'paused-hold', state='paused', poll_seconds=0.01)
        _add_request(root, 'paused-hold', 'req-1', 'Interrupted work', state='interrupted', recovery=True)
        _add_request(root, 'paused-hold', 'req-2', 'Injected work', state='queued', mode='inject')

        # Direct admit_and_inject must respect paused hold.
        with patch('cointos_scheduler.worker.native') as mock_native:
            admitted = worker.admit_and_inject(root, 'paused-hold', 'http://127.0.0.1:1', 'pw', inst['session'], [])
        self.assertEqual(admitted, 0)
        mock_native.assert_not_called()

        # Worker loop must stay idle while paused, then recover once unpaused.
        polls = 0
        done = False
        messages = []

        def fake_poll():
            nonlocal polls
            polls += 1
            if polls == 4:
                # Verify nothing executed while paused, then unpause.
                with contextlib.closing(store.connect(root)) as db:
                    self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'interrupted')
                    self.assertEqual(store.require(db, 'requests', 'req-2')['state'], 'queued')
                with store.transaction(root) as db:
                    cur = store.require(db, 'instances', 'paused-hold')
                    cur['state'] = 'idle'
                    store.put(db, 'instances', 'paused-hold', cur)
            return 0 if done else None

        proc = MagicMock()
        proc.pid = 33333
        proc.poll.side_effect = fake_poll

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal done
            if action.endswith('/prompt'):
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/export'):
                if len([m for m in messages if m.get('type') == 'user']) >= 2:
                    done = True
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(proc, 'http://127.0.0.1:9998', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'paused-hold')

        with contextlib.closing(store.connect(root)) as db:
            self.assertEqual(store.require(db, 'requests', 'req-1')['state'], 'complete')
            self.assertEqual(store.require(db, 'requests', 'req-2')['state'], 'complete')

    def test_private_discard_instance_recovers_scrubs_and_rotates(self):
        root, inst = _setup_instance(
            self.root, 'private-recover',
            privacy={'diagnostics': False, 'completed_turns': 'discard'},
            poll_seconds=0.01,
        )
        _add_request(root, 'private-recover', 'req-1', 'SECRET_USER_INPUT')
        orig_session = inst['session']
        messages = []
        failed_once = False
        rotated = False

        def fake_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal failed_once, rotated
            if method == 'DELETE':
                rotated = True
                return {}
            if action.endswith('/prompt'):
                messages.append({'id': body['id'], 'type': 'user', 'text': body['text']})
                if not failed_once:
                    failed_once = True
                    messages.append({'type': 'assistant', 'finish': 'error', 'error': {'message': 'temporary hiccup'}})
                return {}
            if action.endswith('/synthetic'):
                messages.append({'type': 'assistant', 'finish': 'stop'})
                return {}
            if action.endswith('/export'):
                return {'data': {'info': {'id': inst['session']}, 'messages': list(messages)}}
            return {}

        with patch('cointos_scheduler.worker.launch', return_value=(_make_proc(lambda: rotated), 'http://127.0.0.1:9999', {})),              patch('cointos_scheduler.worker.native', side_effect=fake_native),              patch('cointos_scheduler.worker.observe', return_value=None):
            worker.work(root, 'private-recover')

        with contextlib.closing(store.connect(root)) as db:
            final_inst = store.require(db, 'instances', 'private-recover')
            final_req = store.require(db, 'requests', 'req-1')
            events = store.events(db, 'private-recover')
        self.assertEqual(final_req['state'], 'complete')
        self.assertNotIn('text', final_req)
        self.assertFalse(final_req['content_retained'])
        self.assertNotEqual(final_inst['session'], orig_session)
        self.assertTrue(any(e['kind'] == 'session.rotated' for e in events))
        self.assertFalse(any(e['kind'] == 'output' for e in events))


    def test_transient_admit_and_inject_error_retries_without_aborting_turn(self):
        root, inst = _setup_instance(self.root, 'inject-retry', poll_seconds=0.01)
        _add_request(root, 'inject-retry', 'req-main', 'Main turn', state='running')
        _add_request(root, 'inject-retry', 'req-inj', 'Steer input', state='queued', mode='inject')

        calls = 0
        def flaky_native(url, pw, action, body=None, method=None, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError('transient reset')
            return {}

        active_injected = []
        with patch('cointos_scheduler.worker.native', side_effect=flaky_native):
            first = worker.admit_and_inject(root, 'inject-retry', 'http://127.0.0.1:1', 'pw', inst['session'], active_injected)
            self.assertEqual(first, 0)
            self.assertEqual(active_injected, [])
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.require(db, 'requests', 'req-inj')['state'], 'queued')

            second = worker.admit_and_inject(root, 'inject-retry', 'http://127.0.0.1:1', 'pw', inst['session'], active_injected)
            self.assertEqual(second, 1)
            self.assertEqual(active_injected, ['req-inj'])
            with contextlib.closing(store.connect(root)) as db:
                self.assertEqual(store.require(db, 'requests', 'req-inj')['state'], 'running')


if __name__ == '__main__':
    unittest.main()
