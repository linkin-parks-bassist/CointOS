import contextlib
import json
import tempfile
from unittest.mock import patch
from pathlib import Path
from cointos_scheduler import inference_health as health, store, worker
from cointos_router import route


def test_provider_quota_retry_after_extends_backend_wait_and_worker_backoff():
    quota = ('RuntimeError: {"message":"Your organization or enterprise has exceeded its Copilot budget.",'
             '"response":{"body":"{\\"error\\":{\\"code\\":\\"quota_exceeded\\"}}"},'
             '"retryAfterMs":1061996425,"status":402,"type":"provider.quota"}')
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        inst = {'id': 'job', 'backend': 'github-copilot/gemini-4-neon'}
        request = {'id': 'input'}
        now = 1000.0
        with patch.object(health.time, 'time', return_value=now):
            with store.transaction(root) as db:
                assert not health.failure(db, inst, request, quota)
                backend = store.require(db, 'backend_health', inst['backend'])
                assert backend['available'] is False
                assert backend['reason'] == 'inference_error'
                assert backend['retry_at'] == now + 1061996.425
            assert health.advertised(root, {
                inst['backend']: {'location': 'hosted', 'provider': 'github-copilot',
                                  'model': 'gemini-4-neon'},
            })[inst['backend']]['available'] is False
    assert worker.retry_delay_with_provider(1, 0.1, 30.0, quota) == 1061996.425
    assert worker.retry_delay_with_provider(12, 0.1, 30.0, 'ordinary transient') == 30.0
    assert health.retry_after_seconds("{'retryAfterMs': 2500}") == 2.5
    assert health.retry_after_seconds('no provider wait') == 0.0


def test_rejection_excludes_advertised_model_until_retry_and_success_clears():
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        inst = {'id': 'job', 'backend': 'fable'}
        request = {'id': 'input'}
        with store.transaction(root) as db:
            assert health.failure(db, inst, request, 'Model unavailable: github-copilot/claude-fable-5')
            health.failure(db, inst, request, 'Model unavailable: github-copilot/claude-fable-5')
            assert len(store.events(db, owner='job')) == 1
        backends = {'fable': {'location': 'hosted', 'provider': 'github-copilot', 'model': 'claude-fable-5'},
                    'sonnet': {'location': 'hosted', 'provider': 'github-copilot', 'model': 'claude-sonnet-5.5'}}
        advertised = health.advertised(root, backends)
        assert advertised['fable']['available'] is False
        decision = route(advertised, station={'directory': str(Path.home() / 'Work')},
                         selector='hosted_default', config={'roles': {'hosted_standard': 'fable'}})
        assert decision.backend == 'sonnet'
        retry_at = advertised['fable']['availability']['retry_at']
        with patch.object(health.time, 'time', return_value=retry_at):
            expired = health.advertised(root, backends)['fable']
        assert expired['available'] is None
        assert expired['availability']['available'] is None
        assert expired['availability']['last_observed_available'] is False
        with store.transaction(root) as db:
            health.success(db, inst)
        assert health.advertised(root, backends)['fable']['available'] is True


def test_silent_wait_watchdog_reports_once_and_resets_on_progress_or_hold():
    watchdog = health.ProgressWatchdog(seconds=10, now=0)
    assert not watchdog.observe('a', now=0)
    assert not watchdog.observe('a', now=9)
    assert watchdog.observe('a', now=10)
    assert not watchdog.observe('a', now=20)
    assert not watchdog.observe('b', now=21)
    assert not watchdog.observe('b', waiting=True, now=40)
    assert not watchdog.observe('b', now=49)
    assert watchdog.observe('b', now=50)


def test_arbitrary_alphabetical_hosted_model_is_never_a_fallback():
    import pytest
    with pytest.raises(ValueError):
        route({'a-fable': {'location': 'hosted', 'provider': 'github-copilot', 'model': 'claude-fable-5'}},
              selector='hosted_default')


def test_streamed_reasoning_resets_frozen_history_but_missing_receipts_do_not():
    watchdog = health.ProgressWatchdog(seconds=10, now=0)
    assert not watchdog.observe('unchanged export', progress='delta-1', now=0)
    assert not watchdog.observe('unchanged export', progress='delta-2', now=9)
    # Loss of the observer or missing receipts cannot manufacture progress.
    assert not watchdog.observe('unchanged export', now=10)
    assert watchdog.observe('unchanged export', progress='delta-2', now=19)
    assert not watchdog.observe('unchanged export', progress='delta-2', now=30)
    assert not watchdog.observe('unchanged export', progress='delta-3', now=31)
    assert not watchdog.observe('unchanged export', waiting=True, now=50)
    assert watchdog.observe('unchanged export', progress='delta-3', now=60)


def test_active_prefill_advance_is_progress_not_a_silent_wait():
    # A long prompt can prefill for minutes with no history or stream delta.
    watchdog = health.ProgressWatchdog(seconds=300, abort_seconds=600, now=0)
    assert not watchdog.observe('unchanged export', progress=(None, 1024), now=0)
    assert not watchdog.observe('unchanged export', progress=(None, 8192), now=250)
    assert not watchdog.observe('unchanged export', progress=(None, 24576), now=500)
    assert not watchdog.should_abort(now=1099)
    # A genuinely frozen cursor still reports and aborts.
    assert watchdog.observe('unchanged export', progress=(None, 24576), now=1100)


def test_prefill_progress_reads_only_the_owner_cursor_while_it_is_active():
    def telemetry(read, decode, position):
        return lambda url, token, timeout: {
            'instances': {'job': {'reading': read, 'executing': read, 'decoding': decode,
                                  'prefill_position': position}}}

    assert health.native_prefill_progress(
        'http://127.0.0.1:4212', 'tok', 'job', fetcher=telemetry(1, 0, 46568)) == 46568
    assert health.native_prefill_progress(
        'http://127.0.0.1:4212', 'tok', 'job', fetcher=telemetry(0, 1, 46568)) is None
    assert health.native_prefill_progress(
        'http://127.0.0.1:4212', 'tok', 'other', fetcher=telemetry(1, 0, 46568)) is None
    assert health.native_prefill_progress(
        'http://127.0.0.1:4212', 'tok', 'job', fetcher=telemetry(1, 0, 0)) is None
    assert health.native_prefill_progress('', 'tok', 'job', fetcher=telemetry(1, 0, 46568)) is None


def test_stream_receipts_are_content_free_and_scoped_to_session_and_request():
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        instance = {'id': 'job', 'session': 'session-1', 'active_request': 'input-1'}
        request = {'id': 'input-1'}
        with store.transaction(root) as db:
            for kind in ('session.reasoning.delta', 'session.text.delta'):
                event = {'id': kind, 'type': kind,
                         'data': {'sessionID': 'session-1', 'delta': 'PRIVATE_CANARY'}}
                health.record_stream_progress(db, instance, event)
                assert health.stream_progress(db, instance, request) == kind
                assert 'PRIVATE_CANARY' not in str(store.get(db, 'native_progress', 'job'))
            for event in (
                {'type': 'session.tool.progress', 'data': {'sessionID': 'session-1', 'delta': 'heartbeat'}},
                {'type': 'session.reasoning.delta', 'data': {'sessionID': 'other', 'delta': 'text'}},
                {'type': 'session.text.delta', 'data': {'sessionID': 'session-1', 'delta': ''}},
                {'type': 'session.text.delta', 'data': None},
            ):
                health.record_stream_progress(db, instance, event)
                assert health.stream_progress(db, instance, request) == 'session.text.delta'
            assert health.stream_progress(db, instance, {'id': 'next-input'}) is None
            assert health.stream_progress(db, {**instance, 'session': 'new-session'}, request) is None


def test_item_level_reasoning_advances_receipt_without_storing_encrypted_content():
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        instance = {'id': 'job', 'session': 'session-1', 'active_request': 'input-1'}
        request = {'id': 'input-1'}
        with store.transaction(root) as db:
            for index, kind in enumerate(('session.reasoning.started', 'session.reasoning.ended')):
                event = {'id': f'item-{index}', 'type': kind,
                         'data': {'sessionID': 'session-1', 'ordinal': index,
                                  'native': {'itemId': 'rs_1',
                                             'reasoningEncryptedContent': 'ENCRYPTED_CANARY'}}}
                health.record_stream_progress(db, instance, event)
                receipt = health.stream_progress(db, instance, request)
                assert receipt == f'item-{index}'
                assert 'ENCRYPTED_CANARY' not in str(store.get(db, 'native_progress', 'job'))
            health.record_stream_progress(db, instance, {
                'id': 'item-foreign', 'type': 'session.reasoning.started',
                'data': {'sessionID': 'other', 'native': {'itemId': 'rs_2'}}})
            health.record_stream_progress(db, instance, {
                'id': 'item-missing-session', 'type': 'session.reasoning.ended', 'data': {}})
            assert health.stream_progress(db, instance, request) == 'item-1'


def test_declared_tool_call_holds_watchdog_until_its_own_timeout():
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        with store.transaction(root) as db:
            def tool(event_type, call_id, at, timeout=None):
                data = {'id': call_id}
                if timeout is not None:
                    data['input'] = {'timeout': timeout}
                db.execute(
                    "INSERT INTO events(owner,kind,body,at) VALUES(?,?,?,?)",
                    ('job', 'output', json.dumps({'output': {'type': event_type, 'data': data}}), at),
                )
            tool('session.tool.called', 'bounded', 1000.0, timeout=2400000)
            # Active inside the declared 40-minute bound, including past the
            # old 900 s scan window.
            assert health.declared_tool_running(db, 'job', since=900.0, until=1600.0)
            assert health.declared_tool_running(db, 'job', until=2800.0)
            # Past its declared timeout it must not mask a wedge or abort.
            assert not health.declared_tool_running(db, 'job', until=3401.0)
        with store.transaction(root) as db:
            db.execute("DELETE FROM events WHERE owner='job'")
            tool('session.tool.called', 'unbounded', 1000.0)
            assert not health.declared_tool_running(db, 'job', until=1200.0)
            tool('session.tool.success', 'unbounded', 1100.0)
            assert not health.declared_tool_running(db, 'job', until=1200.0)
            tool('session.tool.called', 'done', 1000.0, timeout=2400000)
            tool('session.tool.failed', 'done', 1100.0)
            assert not health.declared_tool_running(db, 'job', until=1200.0)

    # A held watchdog reports and aborts 300/600 s after the bounded tool ends.
    watchdog = health.ProgressWatchdog(seconds=300, abort_seconds=600, now=0)
    assert not watchdog.observe('still running tool', now=0)
    assert watchdog.observe('still running tool', now=300)
    for at in range(315, 1500, 15):
        watchdog.hold(now=at)
        assert not watchdog.observe('still running tool', now=at)
        assert not watchdog.should_abort(now=at)
    assert not watchdog.observe('still running tool', now=1699)
    assert watchdog.observe('still running tool', now=1800)
    assert not watchdog.should_abort(now=2084)
    assert watchdog.should_abort(now=2085)


def test_watchdog_should_abort_fires_once_at_hard_limit_and_resets_on_progress():
    watchdog = health.ProgressWatchdog(seconds=10, abort_seconds=25, now=0)
    assert not watchdog.observe('a', now=0)
    assert watchdog.observe('a', now=10)
    assert not watchdog.should_abort(now=24)
    assert watchdog.should_abort(now=25)
    assert not watchdog.should_abort(now=30)
    # Progress resets both reported and aborted flags.
    assert not watchdog.observe('b', now=31)
    assert not watchdog.should_abort(now=55)
    assert watchdog.should_abort(now=56)
    # Waiting/paused suppresses abort.
    assert not watchdog.observe('b', waiting=True, now=57)
    assert not watchdog.should_abort(waiting=True, now=100)


def test_stall_timeout_recovery_bounds_and_terminal_classification():
    from cointos_scheduler import worker
    assert health.category('stall_timeout: exceeded hard limit') == 'stall_timeout'
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        inst = {'id': 'job1', 'backend': 'local'}
        req = {'id': 'req1', 'state': 'running'}
        with store.transaction(root) as db:
            store.put(db, 'instances', 'job1', inst)
            store.put(db, 'requests', 'req1', req)
        # First two aborts permit automatic recovery.
        term1, err1 = worker._record_stall_abort(root, 'job1', 'req1', 600, 2)
        assert not term1 and 'recovery 1/2' in err1
        term2, err2 = worker._record_stall_abort(root, 'job1', 'req1', 600, 2)
        assert not term2 and 'recovery 2/2' in err2
        # Third abort exceeds hard limit and marks terminal stall_timeout.
        term3, err3 = worker._record_stall_abort(root, 'job1', 'req1', 600, 2)
        assert term3 and err3.startswith('stall_timeout:')
        with store.transaction(root) as db:
            current = store.require(db, 'requests', 'req1')
            assert health.failure(db, inst, current, err3, retrying=False) is True
            assert current['inference_failure'] == 'stall_timeout'


def test_abort_stalled_native_terminates_wedged_process_when_abort_does_not_unwind():
    import threading
    from cointos_scheduler import worker

    abort_calls = []
    release = threading.Event()
    waiter = threading.Thread(target=release.wait, daemon=True)
    waiter.start()

    class FakeProcess:
        def __init__(self):
            self.terminated = False
            self.killed = False
            self.code = None
        def poll(self):
            return self.code
        def terminate(self):
            self.terminated = True
            self.code = -15
            release.set()
        def kill(self):
            self.killed = True
            self.code = -9
            release.set()
        def wait(self, timeout=None):
            return self.code

    proc = FakeProcess()
    worker._abort_stalled_native(
        'http://127.0.0.1:1', 'pw', 'ses_1', waiter, proc,
        abort_fn=lambda url, pw, ses: abort_calls.append(ses),
        grace_seconds=0.01,
    )
    assert abort_calls == ['ses_1']
    assert proc.terminated is True
    assert not waiter.is_alive()


def test_abort_stalled_native_uses_opencode_v2_interrupt_and_preserves_daemon_when_unwound():
    import threading
    from unittest.mock import patch
    from cointos_scheduler import worker

    called = []
    release = threading.Event()
    waiter = threading.Thread(target=release.wait, daemon=True)
    waiter.start()

    def fake_native(url, pw, action, body=None, timeout=None):
        called.append((url, pw, action, body))
        release.set()
        return {'interrupted': True}

    class GuardedProcess:
        def __init__(self):
            self.terminated = False
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True

    proc = GuardedProcess()
    with patch.object(worker, 'native', side_effect=fake_native):
        worker._abort_stalled_native('http://127.0.0.1:45953', 'pw', 'ses_1', waiter, proc, grace_seconds=1.0)
    assert called == [('http://127.0.0.1:45953', 'pw', 'session/ses_1/interrupt', {})]
    assert proc.terminated is False
    assert not waiter.is_alive()


def test_queued_behind_local_job_disambiguates_queue_wait_from_native_wedge():
    # Owner queued while another owner is decoding -> queued_behind_local_job (True).
    busy_other = lambda url, tok, t: {
        'requests': [
            {'instance': 'other', 'decoding': True},
            {'instance': 'mytrym', 'reading': False, 'executing': False, 'decoding': False},
        ]
    }
    assert health.queued_behind_local_job('http://127.0.0.1:4212', 'tok', 'mytrym', fetcher=busy_other) is True
    # Engine idle or serving nobody -> real native_wedge (False).
    nobody_active = lambda url, tok, t: {
        'requests': [
            {'instance': 'mytrym', 'reading': False, 'executing': False, 'decoding': False},
        ]
    }
    assert health.queued_behind_local_job('http://127.0.0.1:4212', 'tok', 'mytrym', fetcher=nobody_active) is False
    # Owner itself active -> not queued behind another job (False).
    self_active = lambda url, tok, t: {
        'requests': [
            {'instance': 'mytrym', 'decoding': True},
            {'instance': 'other', 'decoding': True},
        ]
    }
    assert health.queued_behind_local_job('http://127.0.0.1:4212', 'tok', 'mytrym', fetcher=self_active) is False
    # Hosted owner absent from local telemetry -> False.
    hosted = lambda url, tok, t: {'requests': [{'instance': 'other', 'decoding': True}]}
    assert health.queued_behind_local_job('http://127.0.0.1:4212', 'tok', 'hosted_job', fetcher=hosted) is False


def test_expired_subscription_signin_is_terminal_access_refusal():
    errors = [
        'This ChatGPT sign-in has expired or was revoked. Connect again.',
        'OAuth invalid_grant: refresh_token_reused',
        'Your refresh token has already been used',
    ]
    for error in errors:
        assert health.category(error) == 'access_refused'
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            with store.transaction(root) as db:
                assert health.failure(db, {'id': 'job', 'backend': 'openai/sol'}, {'id': 'input'}, error)
                event = store.events(db, owner='job')[0]
                assert event['data']['retrying'] is False
    assert health.category('connection reset by peer') == 'inference_error'


def test_explicit_provider_schema_rejection_is_terminal_but_transport_errors_retry():
    errors = [
        {'type': 'provider.invalid-request', 'status': 400,
         'message': "type has to be either 'image_url' or 'text'"},
        'RuntimeError: {"response":{"body":"{\\"error\\":{\\"code\\":\\"invalid_request_body\\"}}"}}',
    ]
    for error in errors:
        assert health.category(error) == 'invalid_request'
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            with store.transaction(root) as db:
                assert health.failure(db, {'id': 'job', 'backend': 'hosted'}, {'id': 'input'}, error)
                assert store.events(db, owner='job')[0]['data']['retrying'] is False
    for error in ('HTTP 400', 'HTTP 429 rate limit', 'HTTP 503', 'connection reset by peer'):
        assert health.category(error) == 'inference_error'


def test_surviving_unsupported_image_refusal_is_terminal_not_replayed():
    error = ('upstream refused request (HTTP 400): model does not support image input')
    assert health.category(error) == 'invalid_request'
    with tempfile.TemporaryDirectory() as tmp:
        root = store.initialize(tmp)
        with store.transaction(root) as db:
            assert health.failure(db, {'id': 'job', 'backend': 'local'}, {'id': 'input'}, error)
            assert store.events(db, owner='job')[0]['data']['retrying'] is False


def test_deliberate_native_abort_is_not_a_backend_failure():
    errors = [
        "{'type': 'aborted', 'message': 'Step interrupted'}",
        {'type': 'aborted', 'message': 'Step interrupted'},
        'Step interrupted',
        'Step interrupted (user): native recovery did not finish; retained work will retry',
        'turn interrupted before completion',
    ]
    for error in errors:
        assert health.category(error) == 'interrupted'
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            with store.transaction(root) as db:
                assert health.failure(db, {'id': 'job', 'backend': 'local'}, {'id': 'input'}, error) is False
                assert store.events(db, owner='job') == []
            with contextlib.closing(store.connect(root)) as db:
                assert store.get(db, 'backend_health', 'local') is None
    # Transport failures are still backend failures, not deliberate aborts.
    assert health.category('Connection aborted.') == 'inference_error'
    assert health.category('connection reset by peer') == 'inference_error'


def test_paused_instance_unavailable_is_lifecycle_not_backend_failure():
    errors = [
        "{'type': 'provider.auth', 'message': 'Provider request failed with HTTP 403: instance is unavailable', 'status': 403, 'response': {'body': 'instance is unavailable'}}",
        'Provider request failed with HTTP 403: instance is unavailable',
    ]
    for error in errors:
        assert health.category(error) == 'instance_unavailable'
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            with store.transaction(root) as db:
                assert health.failure(db, {'id': 'job', 'backend': 'local'}, {'id': 'input'}, error) is False
                assert store.events(db, owner='job') == []
            with contextlib.closing(store.connect(root)) as db:
                assert store.get(db, 'backend_health', 'local') is None
    # A real provider authentication refusal still marks the backend unavailable.
    assert health.category('Provider request failed with HTTP 401: invalid_api_key') == 'access_refused'


def test_integrator_model_unavailability_overrides_invalid_request_wrapper():
    errors = [
        {
            'type': 'provider.invalid-request',
            'status': 400,
            'message': 'The requested model is not available for integrator "opencode". Verify the correct Copilot-Integration-Id header is being sent.',
            'response': {
                'body': '{"error":{"message":"The requested model is not available for integrator \\"opencode\\".","code":"model_not_available_for_integrator","param":"model","type":"invalid_request_error"}}'
            },
        },
        'provider.invalid-request: model_not_supported for this endpoint',
    ]
    for error in errors:
        assert health.category(error) == 'model_unavailable'
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(tmp)
            with store.transaction(root) as db:
                assert health.failure(db, {'id': 'job', 'backend': 'github-copilot/gpt-5.4-nano'}, {'id': 'input'}, error)
                event = store.events(db, owner='job')[0]
                assert event['data']['reason'] == 'model_unavailable'
                assert event['data']['retrying'] is False
            advertised = health.advertised(root, {'github-copilot/gpt-5.4-nano': {'location': 'hosted'}})
            assert advertised['github-copilot/gpt-5.4-nano']['available'] is False
