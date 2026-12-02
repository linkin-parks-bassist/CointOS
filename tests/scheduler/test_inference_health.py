import tempfile
from cointos_scheduler import inference_health as health, store
from cointos_router import route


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
        decision = route(advertised, selector='hosted_default', config={'roles': {'hosted_standard': 'fable'}})
        assert decision.backend == 'sonnet'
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
