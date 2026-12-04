"""Read-only provider allowance and catalog pricing for spawn decisions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import sqlite3
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from cointos_router.policy import backend_provider
from . import discovery

class NoCredentialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def numbers(record, keys):
    return {key: record[key] for key in keys
            if type(record.get(key)) in (int, float) and math.isfinite(record[key])}


def read_json(url, token, *, scheme='Bearer', headers=None):
    request = Request(url, headers={
        'Authorization': f'{scheme} {token}',
        'User-Agent': 'opencode',
        'Accept': 'application/json',
        **(headers or {}),
    })
    with build_opener(NoCredentialRedirects()).open(request, timeout=5) as response:
        return json.load(response)


def observe_local_models(backend):
    """Identify models reported by the configured local serving endpoint."""
    endpoint = backend.get('url') or ''
    try:
        url = urlsplit(endpoint)
        if url.scheme != 'http' or url.hostname not in ('127.0.0.1', '::1', 'localhost'):
            return {'status': 'unknown'}
        if url.username or url.password or url.query or url.fragment:
            return {'status': 'unknown'}
        endpoint = endpoint.rstrip('/')
        endpoint += '/models' if endpoint.endswith('/v1') else '/v1/models'
        with build_opener(NoCredentialRedirects()).open(endpoint, timeout=2) as response:
            payload = json.load(response)
        models = []
        for item in payload.get('data', []):
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                continue
            models.append({key: item[key] for key in ('id', 'display_name') if isinstance(item.get(key), str)})
        if models:
            return {'status': 'reported', 'models': models, 'observed_at': datetime.now(timezone.utc).isoformat()}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {'status': 'unknown'}


def copilot_allowance(credential):
    account = read_json('https://api.github.com/copilot_internal/user',
                        credential.get('refresh') or credential['access'], scheme='token')
    snapshot = account['quota_snapshots']['premium_interactions']
    usage = numbers(snapshot, ('remaining', 'entitlement', 'credits_used',
                               'percent_remaining', 'overage_count'))
    for field in ('overage_permitted', 'unlimited', 'token_based_billing'):
        if type(snapshot.get(field)) is bool:
            usage[field] = snapshot[field]
    reset = account.get('quota_reset_date_utc')
    return {'reset_at': reset, **usage} if usage and isinstance(reset, str) else usage


def go_windows(token, headers=None):
    response = read_json('https://opencode.ai/zen/go/v1/usage', token, headers=headers)
    windows = {}
    for key, label in [('rolling', '5h'), ('weekly', 'week'), ('monthly', 'month')]:
        window = response['usage'].get(key) or {}
        percent = numbers(window, ('percent',)).get('percent')
        if percent is not None:
            reset = window.get('resetsAt')
            windows[label] = {
                'percent_remaining': round(max(0, min(100, 100 - percent)), 2),
                'limited': window.get('status') == 'rate-limited',
                **({'reset_at': reset} if isinstance(reset, str) else {}),
            }
    return windows


def go_allowance(credential):
    windows = go_windows(credential['key'])
    return {'windows': windows} if windows else {}


def console_allowance(credential):
    org = credential['metadata']['orgID']
    token = credential['access']
    result = {}
    # The Go windows and workspace budget can be independently unavailable.
    try:
        windows = go_windows(token, {'x-opencode-org-id': org})
        if windows:
            result['go_windows'] = windows
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        limits = read_json('https://opencode.ai/console/api/policies/current-budgets',
                           token, headers={'x-org-id': org})
        result['workspace_budgets'] = []
        for budget in limits:
            amounts = numbers(budget, ('limitDollars', 'spentDollars'))
            if len(amounts) != 2:
                continue
            models = [model['modelID'] for model in budget.get('models', [])
                      if isinstance(model.get('modelID'), str)]
            result['workspace_budgets'].append({
                'limit_usd': amounts['limitDollars'],
                'spent_usd': amounts['spentDollars'],
                'remaining_usd': round(max(0, amounts['limitDollars'] - amounts['spentDollars']), 4),
                'per_model': budget.get('per') == 'model',
                'shared': budget.get('shared') is True,
                'all_models': budget.get('coverage') == 'all',
                'model_ids': models,
                **({'reset_at': budget['resetsAt']} if isinstance(budget.get('resetsAt'), str) else {}),
            })
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return result


def openai_windows(limits):
    windows = {}
    for key in ('primary', 'secondary'):
        window = limits.get(key + '_window') or {}
        used = numbers(window, ('used_percent',)).get('used_percent')
        if used is not None:
            windows[key] = {'percent_remaining': round(max(0, min(100, 100 - used)), 2),
                            **numbers(window, ('limit_window_seconds', 'reset_at'))}
    return {'windows': windows, 'limited': limits.get('limit_reached') is True} if windows else {}


def openai_allowance(credential):
    headers = {'User-Agent': 'codex_cli_rs'}
    account_id = (credential.get('metadata') or {}).get('accountID')
    if isinstance(account_id, str) and account_id:
        headers['ChatGPT-Account-Id'] = account_id
    response = read_json('https://chatgpt.com/backend-api/wham/usage', credential['access'], headers=headers)
    expected_user = credential.get('usage_user_id')
    if expected_user and (response.get('user_id') != expected_user or response.get('account_id') != account_id):
        return {}
    usage = openai_windows(response.get('rate_limit') or {})
    extra = {}
    for entry in response.get('additional_rate_limits') or []:
        name = entry.get('limit_name')
        limit = openai_windows(entry.get('rate_limit') or {})
        if isinstance(name, str) and limit:
            extra[name] = limit
    if extra:
        usage['additional_limits'] = extra
    return usage


def deepseek_allowance(credential):
    response = read_json('https://api.deepseek.com/user/balance', credential['key'])
    balances = []
    for entry in response['balance_infos']:
        if entry.get('currency') not in ('USD', 'CNY'):
            continue
        values = {key: float(entry[key]) for key in ('total_balance', 'granted_balance', 'topped_up_balance')}
        if all(math.isfinite(value) for value in values.values()):
            balances.append({'currency': entry['currency'], **values})
    return {'available': response.get('is_available') is True, 'balances': balances}


ADAPTERS = {
    'github-copilot': copilot_allowance,
    'opencode-go': go_allowance,
    'opencode': console_allowance,
    'openai': openai_allowance,
    'deepseek': deepseek_allowance,
}


def bound_codex_credential(binding, source_db, row):
    if not isinstance(binding, dict) or not row or source_db != binding.get('source_db'):
        return None
    if row['id'] != binding.get('credential_id'):
        return None
    auth_file = Path(binding['auth_file']).expanduser()
    tokens = json.loads(auth_file.read_text())['tokens']
    if (not binding.get('user_id') or not binding.get('account_id')
            or tokens.get('account_id') != binding['account_id']):
        return None
    return {'access': tokens['access_token'], 'metadata': {'accountID': tokens['account_id']},
            'usage_user_id': binding['user_id']}


def read_allowance(provider, source_db, key_env=None, codex_binding=None):
    if provider == 'local':
        return {'status': 'local'}
    if provider not in ADAPTERS:
        return {'status': 'unknown', 'reason': 'provider_usage_unsupported'}
    try:
        row = discovery._selected_row(discovery._credential_rows(source_db, provider)) if source_db else None
        if row:
            credential = json.loads(row['value'])
        elif key_env and os.environ.get(key_env):
            credential = {'key': os.environ[key_env]}
        else:
            return {'status': 'unknown', 'reason': 'credential_source_unavailable'}
        source = provider
        if provider == 'openai' and credential.get('methodID') == 'chatgpt-token-sharing':
            bound = bound_codex_credential(codex_binding, source_db, row)
            if bound:
                credential = bound
                source = 'codex'
        usage = ADAPTERS[provider](credential)
        if usage:
            return {'status': 'reported', 'source': source,
                    'observed_at': datetime.now(timezone.utc).isoformat(), **usage}
    except HTTPError as error:
        if error.code in (401, 403):
            return {'status': 'unknown', 'reason': 'provider_usage_access_refused'}
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {'status': 'unknown', 'reason': 'provider_usage_unavailable'}


@lru_cache(maxsize=4)
def _load_catalog(path, mtime_ns):
    return json.loads(path.read_text())


@lru_cache(maxsize=1)
def _online_catalog(refresh_window):
    try:
        request = Request('https://models.dev/api.json', headers={'User-Agent': 'opencode'})
        with urlopen(request, timeout=5) as response:
            catalog = json.load(response)
        if isinstance(catalog, dict) and catalog:
            return catalog, datetime.now(timezone.utc).isoformat()
    except (OSError, ValueError):
        pass
    return {}, None


def model_catalog(config):
    online, observed_at = _online_catalog(int(monotonic() // 900))
    if online:
        return online, observed_at, 'models.dev'
    opts = config.get('opencode_discovery')
    cache_home = opts.get('xdg_cache_home') if isinstance(opts, dict) else None
    homes = [Path(cache_home).expanduser()] if cache_home else []
    homes.extend([Path(discovery.default_xdg()['XDG_CACHE_HOME']), Path.home() / '.cache'])
    for home in homes:
        path = home / 'opencode/models.json'
        try:
            modified = path.stat()
            return _load_catalog(path, modified.st_mtime_ns), datetime.fromtimestamp(
                modified.st_mtime, timezone.utc).isoformat(), 'OpenCode models.dev cache'
        except (OSError, ValueError):
            continue
    return {}, None, None


def pricing(model, catalog_at, catalog_source):
    cost = model.get('cost')
    if not isinstance(cost, dict):
        return {'status': 'unknown'}
    keys = ('input', 'output', 'cache_read', 'cache_write')
    rates = numbers(cost, keys)
    if not rates:
        return {'status': 'unknown'}
    tiers = []
    for item in cost.get('tiers') or []:
        if not isinstance(item, dict) or not isinstance(item.get('tier'), dict):
            continue
        tier = item['tier']
        if tier.get('type') == 'context' and type(tier.get('size')) is int:
            tiers.append({'above_input_tokens': tier['size'], **numbers(item, keys)})
    return {'status': 'reference', 'unit': 'USD_per_million_tokens',
            'source': catalog_source, 'catalog_observed_at': catalog_at,
            **rates, **({'tiers': tiers} if tiers else {})}


def usage_provider(backend_id, backend):
    provider = backend_provider(backend_id, backend)
    if (provider == 'go' and backend.get('location') == 'hosted'
            and backend.get('url', '').rstrip('/') == 'https://opencode.ai/inference/go/openai/v1'):
        return 'opencode-go'
    return provider


def describe(config, backend_ids):
    if not backend_ids:
        return {}
    hosted = any(config['backends'].get(key, {}).get('location') == 'hosted' for key in backend_ids)
    catalog, catalog_at, catalog_source = model_catalog(config) if hosted else ({}, None, None)
    providers = {}
    for backend_id in backend_ids:
        backend = config['backends'].get(backend_id)
        if not backend:
            continue
        provider = backend_provider(backend_id, backend)
        entry = providers.setdefault(provider, {'models': {}, 'allowances': []})
        model = catalog.get(usage_provider(backend_id, backend), {}).get('models', {}).get(backend.get('model'), {})
        entry['models'][backend_id] = (
            {'status': 'local'} if provider == 'local' else pricing(model, catalog_at, catalog_source)
        )
    accounts = {}
    for provider, entry in providers.items():
        for backend_id in entry['models']:
            backend = config['backends'][backend_id]
            account = (provider, usage_provider(backend_id, backend),
                       backend.get('source_db'), backend.get('api_key_env'))
            accounts.setdefault(account, []).append(backend_id)
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = {account: pool.submit(read_allowance, *account[1:], config.get('openai_codex_usage')) for account in accounts}
        for account, ids in accounts.items():
            provider = account[0]
            providers[provider]['allowances'].append({
                'backend_ids': ids, **pending[account].result(),
            })
    return providers
