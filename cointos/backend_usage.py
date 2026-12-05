"""Agent-facing allowance rows for the station-filtered scheduler catalog."""
from datetime import datetime, timezone


def _window_name(name, seconds):
    if type(seconds) is int and seconds > 0:
        for size, unit in ((86400, 'day'), (3600, 'hour'), (60, 'minute')):
            if seconds % size == 0:
                count = seconds // size
                return f"{count} {unit}{'s' if count != 1 else ''}"
    return name


def _reset(row):
    stamp = row.get('reset_at')
    if type(stamp) in (int, float):
        try:
            row['reset_at'] = datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec='seconds')
        except (ValueError, OverflowError, OSError):
            row.pop('reset_at')
    return row


def _meter_rows(allowance):
    common = {k: allowance[k] for k in ('status', 'source', 'observed_at', 'limited', 'reason') if k in allowance}
    rows = []
    for group, limits in [(None, allowance), *allowance.get('additional_limits', {}).items()]:
        for name, window in (limits.get('windows') or limits.get('go_windows') or {}).items():
            row = {**common, 'window': _window_name(name, window.get('limit_window_seconds')),
                   **{k: window[k] for k in ('percent_remaining', 'limited', 'reset_at') if k in window}}
            if group:
                row['limit'] = group
                if 'limited' in limits:
                    row['limited'] = limits['limited']
            rows.append(_reset(row))
    for budget in allowance.get('workspace_budgets', []):
        rows.append(_reset({**common, **budget}))
    if not rows:
        rows.append(_reset({**common, **{k: allowance[k] for k in
            ('remaining', 'entitlement', 'credits_used', 'percent_remaining', 'reset_at', 'unlimited',
             'overage_permitted', 'overage_count', 'token_based_billing') if k in allowance}}))
    return rows


def summarize(backends, providers):
    """Preserve shared and distinct allowance scopes, including missing observations."""
    usage = []
    by_backend = {}
    for provider in dict.fromkeys(row['provider'] for row in backends):
        ids = [row['id'] for row in backends if row['provider'] == provider]
        entry = providers.get(provider, {})
        allowances = list(entry.get('allowances', []))
        covered = {name for allowance in allowances for name in allowance.get('backend_ids', [])}
        missing = [name for name in ids if name not in covered]
        if missing:
            allowances.append({'backend_ids': missing, 'status': 'unknown', 'reason': 'budget_lookup_unavailable'})
        for allowance in allowances:
            names = [name for name in allowance.get('backend_ids', []) if name in ids]
            if not names:
                continue
            meters = _meter_rows(allowance)
            if provider == 'local' and entry.get('capacity'):
                meters[0].update(entry['capacity'])
            for meter in meters:
                summary = {'provider': provider, **meter}
                if len(allowances) > 1:
                    summary['backend_ids'] = names
                usage.append(summary)
            for name in names:
                by_backend[name] = meters
    return usage, by_backend
