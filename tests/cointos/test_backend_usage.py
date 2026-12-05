from cointos.backend_usage import summarize


def test_two_accounts_keep_separate_windows_and_model_scopes():
    models = [{'provider': 'openai', 'id': name} for name in ('a', 'b', 'c')]
    account = {'backend_ids': ['a', 'b'], 'status': 'reported', 'limited': False,
               'windows': {'primary': {'limit_window_seconds': 604800, 'reset_at': 0, 'percent_remaining': 67}}}
    summary, by_model = summarize(models, {'openai': {'allowances': [account]}})
    assert summary[0] == {'provider': 'openai', 'status': 'reported', 'limited': False,
                          'window': '7 days', 'reset_at': '1970-01-01T00:00:00+00:00',
                          'percent_remaining': 67, 'backend_ids': ['a', 'b']}
    assert summary[1]['backend_ids'] == ['c'] and by_model['c'][0]['status'] == 'unknown'
    assert by_model['a'] == by_model['b']
