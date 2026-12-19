"""Pure per-tick invariant and stall detector for events and runtime state."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import sqlite3
import time

from cointos_scheduler import client as runtime_client

_PENDING_DELIVERY_STATUSES = frozenset({'pending', 'admitting', 'sending', 'uncertain', 'evaluating'})
_RUNNING_INSTANCE_STATES = frozenset({'running', 'busy', 'active'})
_ACTIVE_REQUEST_STATES = frozenset({'running', 'pending', 'admitting', 'in_progress'})
_INACTIVE_IDENTITY_STATES = frozenset({'stopped', 'retired', 'deleted', 'archived', 'ended', 'disabled'})


def _as_seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ts = float(value)
    return ts / 1000.0 if ts > 1e12 else ts


def _pick_timestamp(item: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        ts = _as_seconds(item.get(key))
        if ts is not None:
            return ts
    return None


def _load_db_state(events_root: str | Path | None) -> tuple[list[dict], list[dict]]:
    if not events_root:
        return [], []
    db_path = Path(events_root).expanduser() / 'events.sqlite3'
    if not db_path.is_file():
        return [], []
    conn = sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        identities: list[dict] = []
        deliveries: list[dict] = []
        if 'objects' in tables:
            identities = [
                json.loads(row['body'])
                for row in conn.execute("SELECT body FROM objects WHERE kind='identities' ORDER BY rowid")
            ]
        if 'deliveries' in tables:
            if 'events' in tables:
                rows = conn.execute(
                    'SELECT d.id, d.event, d.target, d.subscription, d.status, d.request, d.error, e.at AS at '
                    'FROM deliveries d LEFT JOIN events e ON d.event = e.id ORDER BY d.rowid'
                )
            else:
                rows = conn.execute(
                    'SELECT id, event, target, subscription, status, request, error, NULL AS at '
                    'FROM deliveries ORDER BY rowid'
                )
            deliveries = [dict(row) for row in rows]
        return identities, deliveries
    finally:
        conn.close()


def run_checks(
    events_root,
    scheduler_url: str | None = None,
    runtime_token: str | None = None,
    *,
    now: float | None = None,
    stall_seconds: float = 600,
    runtime_instances: list[dict] | None = None,
    deliveries: list[dict] | None = None,
) -> dict:
    """Evaluate delivery, runtime activity, and identity-ownership invariants."""
    checked_at = float(time.time() if now is None else now)
    findings: list[dict] = []

    identities, db_deliveries = _load_db_state(events_root)
    active_deliveries = db_deliveries if deliveries is None else list(deliveries)

    instances = runtime_instances
    if instances is None and scheduler_url and runtime_token:
        try:
            fetched = runtime_client.call(scheduler_url, runtime_token, 'instances')
            instances = list(fetched) if isinstance(fetched, list) else []
        except Exception as exc:
            findings.append({
                'code': 'runtime_unreachable',
                'severity': 'error',
                'subject': str(scheduler_url),
                'detail': f'failed to query runtime instances: {exc}',
            })
            instances = None

    # (a) Pending deliveries stuck older than stall_seconds or with repeated errors.
    repeated_error_groups: Counter[tuple[str, str]] = Counter()
    flagged_delivery_errors: set[str] = set()
    for item in active_deliveries:
        if not isinstance(item, dict):
            continue
        delivery_id = str(item.get('id') or item.get('event') or 'unknown')
        status = str(item.get('status') or '')
        error = item.get('error')
        if status in _PENDING_DELIVERY_STATUSES:
            ts = _pick_timestamp(item, ('updated_at', 'created_at', 'at'))
            if ts is not None and (checked_at - ts) > stall_seconds:
                age = int(checked_at - ts)
                findings.append({
                    'code': 'delivery_stalled',
                    'severity': 'error',
                    'subject': delivery_id,
                    'detail': f'delivery in status {status!r} for {age}s (limit {int(stall_seconds)}s)',
                })
        if isinstance(error, str) and error.strip():
            error_count = item.get('error_count')
            attempts = item.get('attempts')
            repeats = int(error_count) if isinstance(error_count, int) else (int(attempts) if isinstance(attempts, int) else 0)
            if repeats >= 2:
                flagged_delivery_errors.add(delivery_id)
                findings.append({
                    'code': 'delivery_repeated_errors',
                    'severity': 'error',
                    'subject': delivery_id,
                    'detail': f'delivery failed {repeats} times: {error.strip()}',
                })
            else:
                target = str(item.get('target') or delivery_id)
                repeated_error_groups[(target, error.strip())] += 1

    for (target, err_text), count in sorted(repeated_error_groups.items()):
        if count >= 2:
            findings.append({
                'code': 'delivery_repeated_errors',
                'severity': 'error',
                'subject': target,
                'detail': f'{count} deliveries failed with repeated error: {err_text}',
            })

    # (b) Running runtime instances or requests silent beyond stall_seconds.
    known_instance_ids: set[str] | None = None
    if instances is not None:
        known_instance_ids = set()
        for inst in instances:
            if not isinstance(inst, dict):
                continue
            inst_id = str(inst.get('id') or '')
            if inst_id:
                known_instance_ids.add(inst_id)
            state = str(inst.get('state') or '')
            if state in _RUNNING_INSTANCE_STATES:
                ts = _pick_timestamp(inst, ('last_activity', 'updated_at', 'heartbeat_at', 'started_at', 'at'))
                if ts is not None and (checked_at - ts) > stall_seconds:
                    age = int(checked_at - ts)
                    findings.append({
                        'code': 'runtime_instance_stalled',
                        'severity': 'error',
                        'subject': inst_id or 'unknown',
                        'detail': f'runtime instance in state {state!r} silent for {age}s (limit {int(stall_seconds)}s)',
                    })
            for req in inst.get('requests') or []:
                if not isinstance(req, dict):
                    continue
                req_state = str(req.get('state') or '')
                if req_state not in _ACTIVE_REQUEST_STATES:
                    continue
                req_ts = _pick_timestamp(req, ('last_activity', 'updated_at', 'started_at', 'created_at', 'at'))
                if req_ts is not None and (checked_at - req_ts) > stall_seconds:
                    age = int(checked_at - req_ts)
                    req_id = str(req.get('id') or 'request')
                    subject = f'{inst_id}:{req_id}' if inst_id else req_id
                    findings.append({
                        'code': 'runtime_request_stalled',
                        'severity': 'error',
                        'subject': subject,
                        'detail': f'runtime request in state {req_state!r} silent for {age}s (limit {int(stall_seconds)}s)',
                    })

    # (c) Orphaned active identities without a runtime instance.
    for identity in identities:
        if not isinstance(identity, dict):
            continue
        state = str(identity.get('state') or 'active').lower()
        if state in _INACTIVE_IDENTITY_STATES:
            continue
        ident_id = str(identity.get('id') or 'unknown')
        inst_id = identity.get('instance')
        if not inst_id:
            findings.append({
                'code': 'orphaned_identity',
                'severity': 'error',
                'subject': ident_id,
                'detail': f'active identity (state={state!r}) has no assigned runtime instance',
            })
        elif known_instance_ids is not None and str(inst_id) not in known_instance_ids:
            findings.append({
                'code': 'orphaned_identity',
                'severity': 'error',
                'subject': ident_id,
                'detail': f'active identity references missing runtime instance {inst_id!r}',
            })

    ok = not any(item.get('severity') == 'error' for item in findings)
    return {'ok': ok, 'checked_at': checked_at, 'findings': findings}
