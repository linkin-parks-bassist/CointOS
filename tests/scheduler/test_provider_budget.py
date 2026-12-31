from unittest.mock import patch

from cointos_scheduler import provider_budget


def test_go_reports_remaining_against_each_window():
    meter = {'status': 'ok', 'percent': 20, 'resetsAt': '2026-12-05T00:00:00Z'}
    with patch.object(provider_budget, 'read_json', return_value={'usage': {
        'rolling': meter, 'weekly': {**meter, 'status': 'rate-limited', 'percent': 100}, 'monthly': meter,
    }}):
        windows = provider_budget.go_allowance({'key': 'fixture'})['windows']
    assert windows['5h'] == {'percent_remaining': 80, 'limited': False, 'reset_at': meter['resetsAt']}
    assert windows['week']['limited'] and windows['week']['percent_remaining'] == 0


def test_console_keeps_policy_budgets_and_go_meters_separate():
    quota = {'usage': {'rolling': {'status': 'ok', 'percent': 10}}}
    budget = {'limitDollars': 5, 'spentDollars': 2, 'per': 'set'}
    with patch.object(provider_budget, 'read_json', side_effect=[quota, [budget]]) as fetch:
        result = provider_budget.console_allowance({'access': 'fixture', 'metadata': {'orgID': 'workspace'}})
    assert result['go_windows']['5h']['percent_remaining'] == 90
    assert result['workspace_budgets'][0]['remaining_usd'] == 3
    assert fetch.call_args.kwargs['headers'] == {'x-org-id': 'workspace'}


def test_quota_is_fetched_once_per_credential_source_on_each_request():
    backends = {
        f'github-copilot/{model}': {'location': 'hosted', 'model': model, 'source_db': '/db'}
        for model in ('one', 'two')
    }
    sample = {'quota_reset_date_utc': '2026-12-30', 'quota_snapshots': {
        'premium_interactions': {'remaining': 10, 'entitlement': 100, 'token_based_billing': True,
                                 'unrelated_account_field': 'private'},
    }}
    with (
        patch.object(provider_budget, 'model_catalog', return_value=({}, None, None)),
        patch.object(provider_budget.discovery, '_credential_rows', return_value=[
            {'value': '{"access":"fixture"}', 'time_updated': 1},
        ]),
        patch.object(provider_budget, 'read_json', return_value=sample) as fetch,
    ):
        for _ in range(2):
            view = provider_budget.describe({'backends': backends}, backends)
            allowance, = view['github-copilot']['allowances']
            assert allowance['backend_ids'] == list(backends)
            assert allowance['remaining'] == 10
            assert allowance['token_based_billing'] is True
            assert 'unrelated_account_field' not in allowance
        assert fetch.call_count == 2


def test_openai_queries_bound_account_and_returns_rate_limit_windows():
    response = {'rate_limit': {'primary_window': {'used_percent': 25, 'limit_window_seconds': 18000,
                                                  'reset_at': 1796352000}}}
    with patch.object(provider_budget, 'read_json', return_value=response) as fetch:
        allowance = provider_budget.openai_allowance({
            'access': 'fixture', 'metadata': {'accountID': 'bound-account'},
        })
    assert fetch.call_args.kwargs['headers']['ChatGPT-Account-Id'] == 'bound-account'
    assert allowance['windows']['primary'] == {
        'percent_remaining': 75, 'limit_window_seconds': 18000, 'reset_at': 1796352000,
    }


def test_openai_usage_uses_only_the_bound_codex_account(tmp_path):
    auth_file = tmp_path / 'auth.json'
    auth_file.write_text('{"tokens":{"access_token":"codex","account_id":"account"}}')
    binding = {'source_db': '/db', 'credential_id': 'row', 'auth_file': str(auth_file),
               'account_id': 'account', 'user_id': 'user'}
    row = {'id': 'row', 'value': '{"methodID":"chatgpt-token-sharing","access":"opencode"}', 'time_updated': 1}
    usage = {'account_id': 'account', 'user_id': 'user',
             'rate_limit': {'primary_window': {'used_percent': 20}}}
    with (
        patch.object(provider_budget.discovery, '_credential_rows', return_value=[row]),
        patch.object(provider_budget, 'read_json', return_value=usage) as fetch,
    ):
        result = provider_budget.read_allowance('openai', '/db', codex_binding=binding)
        assert result['source'] == 'codex'
        assert result['windows']['primary']['percent_remaining'] == 80
        assert fetch.call_args.args[1] == 'codex'

        fetch.return_value = {**usage, 'user_id': 'different-user'}
        assert provider_budget.read_allowance('openai', '/db', codex_binding=binding)['status'] == 'unknown'

        binding['credential_id'] = 'other-row'
        provider_budget.read_allowance('openai', '/db', codex_binding=binding)
        assert fetch.call_args.args[1] == 'opencode'


def test_local_serving_identity_comes_from_the_endpoint():
    from io import BytesIO

    payload = b'{"data":[{"id":"active-model","display_name":"Active Model","path":"/internal/weights"}]}'
    with patch.object(provider_budget, 'build_opener') as opener:
        opener.return_value.open.return_value = BytesIO(payload)
        result = provider_budget.observe_local_models({'url': 'http://127.0.0.1:8731/v1'})
        opener.return_value.open.assert_called_once_with('http://127.0.0.1:8731/v1/models', timeout=2)
    assert result['status'] == 'reported'
    assert result['models'] == [{'id': 'active-model', 'display_name': 'Active Model'}]
    assert provider_budget.observe_local_models({'url': 'https://example.invalid'}) == {'status': 'unknown'}


def test_usage_lookup_skips_prices():
    config = {'backends': {'openai/test': {'location': 'hosted', 'model': 'test'}}}
    with patch.object(provider_budget, 'model_catalog') as prices:
        usage = provider_budget.describe(config, config['backends'], include_prices=False)
    prices.assert_not_called()
    assert usage['openai']['allowances'][0]['status'] == 'unknown'


def test_offline_catalog_reads_opencode2_cache_and_ignores_legacy(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    legacy = tmp_path / '.cache/opencode/models.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"legacy": {}}')
    with patch.object(provider_budget, '_online_catalog', return_value=({}, None)):
        assert provider_budget.model_catalog({}) == ({}, None, None)

    catalog_path = tmp_path / '.cache/opencode2/opencode/models.json'
    catalog_path.parent.mkdir(parents=True)
    catalog_path.write_text('{"opencode2": {}}')
    with patch.object(provider_budget, '_online_catalog', return_value=({}, None)):
        catalog, observed_at, source = provider_budget.model_catalog({})
    assert catalog == {'opencode2': {}}
    assert observed_at is not None
    assert source == 'OpenCode models.dev cache'


def test_offline_catalog_honours_configured_cache_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    configured = tmp_path / 'configured'
    (configured / 'opencode').mkdir(parents=True)
    (configured / 'opencode/models.json').write_text('{"configured": {}}')
    (tmp_path / 'home/.cache/opencode2/opencode').mkdir(parents=True)
    (tmp_path / 'home/.cache/opencode2/opencode/models.json').write_text('{"default": {}}')
    config = {'opencode_discovery': {'xdg_cache_home': str(configured)}}
    with patch.object(provider_budget, '_online_catalog', return_value=({}, None)):
        catalog, _, _ = provider_budget.model_catalog(config)
    assert catalog == {'configured': {}}
