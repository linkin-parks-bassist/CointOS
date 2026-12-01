"""Pure data mapper extending a portable bundle with legacy Coin work state."""
from __future__ import annotations

import copy
import hashlib
from zoneinfo import ZoneInfo

from .. import cron, sources

_PROVENANCE_FIELDS = ('user', 'chat', 'created_at', 'cursor', 'runs', 'last_run')


def _digest(kind: str, identity_id: str, legacy_id: str) -> str:
    payload = f'coin:{kind}:{identity_id}:{legacy_id}'.encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:16]


def _require_mapping(value, name: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be a mapping')
    return value


def _require_non_empty_str(value, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{name} must be a non-empty string')
    return value


def _parse_zone(zone_name) -> str:
    zone_str = _require_non_empty_str(zone_name, 'schedule timezone')
    try:
        ZoneInfo(zone_str)
    except KeyError as error:
        raise ValueError(f'unsupported timezone: {zone_str!r}') from error
    return zone_str


def _map_wakeup(identity_id: str, schedule_stream: str, key: str, record: dict) -> tuple[dict, dict, dict | None]:
    if not isinstance(record, dict):
        raise ValueError(f'wakeup record {key!r} must be a mapping')
    _require_non_empty_str(key, 'wakeup key')
    legacy_id = record.get('id', key)
    if legacy_id != key:
        raise ValueError(f'wakeup record id {legacy_id!r} does not match key {key!r}')

    condition = record.get('condition')
    if not isinstance(condition, dict):
        raise ValueError(f'wakeup {key!r} requires a condition mapping')
    kind = condition.get('kind')
    if kind not in ('deadline', 'schedule'):
        raise ValueError(f'unsupported wakeup condition kind: {kind!r}')

    token = _digest('wakeup', identity_id, key)
    source_id = f'schedule.{identity_id}.coin-{token}'
    sub_id = f'subscription.{identity_id}.coin-{token}'

    paused = bool(record.get('paused', False))
    source: dict = {
        'id': source_id,
        'kind': 'timer',
        'stream': schedule_stream,
        'enabled': False,
        'activate_enabled': not paused,
        'missed': 'latest',
    }

    if 'message' in record and record['message'] is not None:
        if not isinstance(record['message'], str):
            raise ValueError(f'wakeup {key!r} message must be a string')
        source['message'] = record['message']

    cursor_seed: dict | None = None
    if kind == 'deadline':
        at = _require_non_empty_str(condition.get('at'), 'deadline at')
        zone = _parse_zone(condition['timezone']) if condition.get('timezone') is not None else None
        due = sources.parse_at(at, zone)
        source['at'] = at
        if zone is not None:
            source['timezone'] = zone
        cursor_seed = {'next': due}
    else:
        expr = _require_non_empty_str(condition.get('cron'), 'schedule cron')
        zone = _parse_zone(condition.get('timezone'))
        cron.parse(expr)
        source['cron'] = expr
        source['timezone'] = zone
        if record.get('cursor') is not None:
            cursor_seed = {'next': sources.parse_at(record['cursor'], zone)}

    if record.get('event') is not None:
        if not isinstance(record['event'],dict):raise ValueError('pending wake event must be a mapping')
        source['legacy_event'] = copy.deepcopy(record['event'])

    provenance: dict = {
        'adapter': 'cointos-coin-work',
        'legacy_id': key,
        'kind': kind,
        'paused': paused,
    }
    for field in _PROVENANCE_FIELDS:
        if field in record:
            provenance[field] = copy.deepcopy(record[field])
    source['provenance'] = provenance

    subscription: dict = {
        'id': sub_id,
        'stream': schedule_stream,
        'target': identity_id,
        'equals': {'publisher': 'source:' + source_id},
    }
    agent = record.get('agent')
    if agent is not None:
        if not isinstance(agent, dict):
            raise ValueError(f'wakeup {key!r} agent must be a mapping')
        subscription['action'] = 'spawn'
        subscription['job'] = copy.deepcopy(agent)

    return source, subscription, cursor_seed


def _map_obligation(identity_id: str, key: str, record: dict) -> dict:
    if not isinstance(record, dict):
        raise ValueError(f'retained request {key!r} must be a mapping')
    _require_non_empty_str(key, 'retained request key')
    legacy_id = record.get('id', key)
    if legacy_id != key:
        raise ValueError(f'retained request id {legacy_id!r} does not match key {key!r}')
    for required in ('user', 'chat', 'instruction', 'created_at'):
        if required not in record:
            raise ValueError(f'retained request {key!r} missing required field {required!r}')
    if not isinstance(record['instruction'], str):
        raise ValueError(f'retained request {key!r} instruction must be a string')

    obligation = {k: copy.deepcopy(v) for k, v in record.items() if k != 'id'}
    obligation['id'] = f'obligation.{identity_id}.coin-{_digest("obligation", identity_id, key)}'
    obligation['legacy_id'] = key
    obligation['state'] = 'active'
    return obligation


def _map_task_watch(identity_id: str, key: str, record: dict) -> dict:
    if not isinstance(record, dict):
        raise ValueError(f'followup item {key!r} must be a mapping')
    _require_non_empty_str(key, 'followup key')
    for required in ('user', 'chat', 'task', 'description', 'created_at'):
        if required not in record:
            raise ValueError(f'followup item {key!r} missing required field {required!r}')

    watch = {k: copy.deepcopy(v) for k, v in record.items()}
    watch['id'] = f'watch.{identity_id}.coin-{_digest("task_watch", identity_id, key)}'
    watch['legacy_key'] = key
    return watch


def extend(bundle: dict, wake_registry: dict | None, retained_requests: dict | None, followups: dict | None) -> dict:
    """Return a new bundle extended with legacy Coin wakeups, obligations, and followups."""
    if not isinstance(bundle, dict) or not isinstance(bundle.get('identity'), dict):
        raise ValueError('bundle must be a mapping with an identity section')
    identity_id = _require_non_empty_str(bundle['identity'].get('id'), 'bundle.identity.id')

    wake_data = _require_mapping(wake_registry, 'wake_registry')
    if wake_data:
        if wake_data.get('version') != 1:
            raise ValueError(f'unsupported wake_registry version: {wake_data.get("version")!r}')
        wakeups = wake_data.get('wakeups', {})
        if not isinstance(wakeups, dict):
            raise ValueError('wake_registry.wakeups must be a mapping')
    else:
        wakeups = {}

    req_data = _require_mapping(retained_requests, 'retained_requests')
    requests = req_data.get('requests', {}) if req_data else {}
    if not isinstance(requests, dict):
        raise ValueError('retained_requests.requests must be a mapping')

    followup_data = _require_mapping(followups, 'followups')
    items = followup_data.get('items', {}) if followup_data else {}
    if not isinstance(items, dict):
        raise ValueError('followups.items must be a mapping')

    result = copy.deepcopy(bundle)
    streams = result.setdefault('streams', [])
    sources_list = result.setdefault('sources', [])
    subscriptions = result.setdefault('subscriptions', [])
    cursor_seeds = result.setdefault('cursor_seeds', {})
    obligations = result.setdefault('obligations', [])
    task_watches = result.setdefault('task_watches', [])

    schedule_stream = f'agent.schedule.{identity_id}'
    existing_streams = {item['id'] for item in streams if isinstance(item, dict) and 'id' in item}
    existing_sources = {item['id'] for item in sources_list if isinstance(item, dict) and 'id' in item}
    existing_subs = {item['id'] for item in subscriptions if isinstance(item, dict) and 'id' in item}
    existing_obligations = {item['id'] for item in obligations if isinstance(item, dict) and 'id' in item}
    existing_watches = {item['id'] for item in task_watches if isinstance(item, dict) and 'id' in item}

    if wakeups and schedule_stream not in existing_streams:
        streams.append({'id': schedule_stream})
        existing_streams.add(schedule_stream)

    for key in sorted(wakeups):
        source, subscription, cursor_seed = _map_wakeup(identity_id, schedule_stream, key, wakeups[key])
        if source['id'] in existing_sources:
            raise ValueError(f'duplicate source id: {source["id"]}')
        if subscription['id'] in existing_subs:
            raise ValueError(f'duplicate subscription id: {subscription["id"]}')
        sources_list.append(source)
        existing_sources.add(source['id'])
        subscriptions.append(subscription)
        existing_subs.add(subscription['id'])
        if cursor_seed is not None:
            cursor_seeds[source['id']] = cursor_seed

    for key in sorted(requests):
        obligation = _map_obligation(identity_id, key, requests[key])
        if obligation['id'] in existing_obligations:
            raise ValueError(f'duplicate obligation id: {obligation["id"]}')
        obligations.append(obligation)
        existing_obligations.add(obligation['id'])

    for key in sorted(items):
        watch = _map_task_watch(identity_id, key, items[key])
        if watch['id'] in existing_watches:
            raise ValueError(f'duplicate task_watch id: {watch["id"]}')
        task_watches.append(watch)
        existing_watches.add(watch['id'])

    return result
