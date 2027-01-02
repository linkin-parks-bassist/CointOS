"""Identity, station and event policy over the public runtime HTTP contract."""
import asyncio
import contextlib
import fcntl
import hmac
import hashlib
import http.client
import importlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
from urllib.parse import urlencode

TERMINAL_JOB_PHASES = ('complete','failed','deleted','cancelled','stopped')
EXPLICIT_HOLD_STATES = ('paused','stopped','deleted')

class RevivalUnavailable(ValueError):
    pass

from aiohttp import web
from cointos_scheduler import client as runtime_client
from cointos_router import from_telemetry, policy as router_policy
from . import backend_access, bundles, chat, chat_media, context as event_context, event_priority, self_wake, sources, storage as dbs, transports, lifecycle, context_control, knowledge, spawning, job_lifecycle, execution as execution_state, runtime_feed, grants, obligations, dashboard, retention, disclosure, dashboard_session, parentage, names, priorities, reply_tracking


def _clean_title(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('title must be a string')
    cleaned = ' '.join(value.split()).strip()
    if not cleaned:
        return None
    return cleaned[:120]


def _spawn_configuration(body):
    """Merge a top-level routing hint into the supplied spawn configuration."""
    configuration = body.get('configuration')
    routing = body.get('routing')
    if routing is None:
        return configuration
    if configuration is None:
        configuration = {}
    if not isinstance(configuration, dict):
        raise ValueError('configuration must be an object')
    return {**configuration, 'routing': routing}


def _derive_title(text, limit=56):
    if not isinstance(text, str):
        return None
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip('#*-•> ').strip()
        if not line:
            continue
        line = ' '.join(line.split())
        for sep in ('. ', ' — ', ' - ', ': '):
            if sep in line and line.index(sep) >= 12:
                line = line[:line.index(sep)].strip()
                break
        if len(line) > limit:
            cut = line[:limit].rsplit(' ', 1)[0].rstrip('.,;:-')
            line = (cut or line[:limit]).strip() + '…'
        return line or None
    return None


def _resolve_ephemeral(db, identifier, *, actor=None):
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError('ephemeral job id or name is required')
    direct = dbs.get(db, 'ephemera', identifier)
    if direct is not None:
        if actor is not None and not parentage.owns(actor, direct, db):
            raise ValueError('ephemeral job belongs to another identity')
        return direct
    key_lower = identifier.strip().lower()
    by_origin = {}
    for item in dbs.objects(db, 'ephemera'):
        if (item.get('name') or '').strip().lower() != key_lower:
            continue
        if actor is not None and not parentage.owns(actor, item, db):
            continue
        origin = job_lifecycle.job_origin(item)
        if origin not in by_origin:
            by_origin[origin] = lifecycle.current_job(db, item)
    if len(by_origin) == 1:
        return next(iter(by_origin.values()))
    if len(by_origin) > 1:
        raise ValueError(f'ambiguous ephemeral name: {identifier}')
    raise KeyError(f'unknown ephemera: {identifier}')


def _list_ephemera(db, actor, body, *, external_sender=None):
    state_filter = body.get('state', 'active')
    if state_filter not in ('active', 'all', 'completed', 'failed', 'stopped', 'paused'):
        raise ValueError('invalid state filter')
    limit = body.get('limit')
    offset = body.get('offset', 0)
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError('limit must be a positive integer')
    if type(offset) is not int or offset < 0:
        raise ValueError('offset must be a nonnegative integer')
    by_origin = {}
    for item in dbs.objects(db, 'ephemera'):
        if item.get('driver') == 'external':
            continue
        if external_sender is not None:
            if item.get('parent_job') != external_sender:
                continue
        elif not parentage.owns(actor, item, db):
            continue
        origin = job_lifecycle.job_origin(item)
        if origin not in by_origin:
            by_origin[origin] = lifecycle.current_job(db, item)
    def _matches_state(job):
        st = (job.get('state') or 'unknown').lower()
        if state_filter == 'all':
            return True
        if state_filter == 'active':
            return st not in ('complete', 'completed', 'failed', 'stopped', 'deleted', 'cancelled')
        if state_filter == 'completed':
            return st in ('complete', 'completed')
        return st == state_filter
    filtered = [job for job in by_origin.values() if _matches_state(job)]
    filtered.sort(key=lambda item: item.get('created_at') or 0, reverse=True)
    from .tool_results import _fields
    return {
        'ephemera': [{**_fields(item, ('id','name','title','state','backend','created_at')),
                      'priority': (item.get('options') or {}).get('priority', 1)}
                     for item in filtered[offset:None if limit is None else offset+limit]],
        'total': len(filtered),
    }


def secret(root):
    path = root / 'token'
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return path.read_text().strip()
    value = secrets.token_urlsafe(32)
    with os.fdopen(fd, 'w') as stream:
        stream.write(value + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    return value


def named(value):
    if not isinstance(value, str) or not value or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.' for c in value):
        raise ValueError('name must contain letters, digits, dots, underscores or hyphens')
    if value in ('.', '..'):
        raise ValueError('invalid name')
    return value


def save_object(service, kind, body):
    ident = named(body['id'])
    if kind in ('stations', 'streams', 'identities'):
        body = spawning.normalize_providers(body)
    if kind == 'streams' and 'preempt' in body:
        event_context.validate_preempt(body['preempt'])
    if kind == 'streams' and 'truncate' in body:
        event_context.validate_truncate(body['truncate'])
    if kind == 'streams' and 'burst_seconds' in body:
        event_context.validate_burst_seconds(body['burst_seconds'])
    if kind in ('streams', 'subscriptions') and 'delivery_mode' in body:
        event_context.validate_delivery_mode(body['delivery_mode'])
    if kind == 'subscriptions' and 'require_ack' in body and not isinstance(body['require_ack'], bool):
        raise ValueError('require_ack must be a boolean')
    if kind == 'subscriptions' and body.get('action') not in (None, 'respawn','spawn'):
        raise ValueError('unsupported subscription action')
    with dbs.transaction(service['root']) as db:
        existing = dbs.get(db, kind, ident)
        if existing is not None and kind in ('stations', 'streams', 'identities'):
            existing = spawning.normalize_providers(existing)
        # Re-registering a stream (e.g. at recording start) preserves operator changes.
        if kind == 'streams' and existing and 'preempt' in existing:
            body = {'preempt': existing['preempt'], **body}
        if existing and existing != body:
            raise ValueError('existing object has different settings')
        if kind == 'streams' and existing is not None:
            return existing
        if kind == 'subscriptions':
            conflict = _find_conflicting_model_facing_subscription(db, body, ignore_id=ident)
            if conflict is not None:
                raise ValueError(
                    f"target {body['target']} already has an enabled subscription to stream "
                    f"{body['stream']} ({conflict['id']})"
                )
        saved=dbs.put(db, kind, ident, body)
        # Only a new public system stream can add automatic subscriptions.
        # Repeated health-probe setup must not scan every job on the event loop.
        if kind == 'streams' and body.get('system') and body.get('public_metadata') and ident != 'system.tools':
            ensure_system_subscriptions(db)
        return saved


def field(value, path):
    for name in path.split('.'):
        if not isinstance(value, dict) or name not in value:
            return None
        value = value[name]
    return value


def delivery_directive(stream_config, event, *, db=None, persistent=True, state=None, recipient=None, now=None):
    """Render any delivery_directive declared by the event's stream (or originating mailbox stream), gated by cooldown."""
    if not persistent or not isinstance(event, dict):
        return None
    source_cfg = stream_config if isinstance(stream_config, dict) else {}
    template = source_cfg.get('delivery_directive')
    if not template and db is not None:
        pub = event.get('publisher')
        if isinstance(pub, str) and pub.startswith('mailbox:'):
            mb = dbs.get(db, 'streams', 'mailbox.' + pub[len('mailbox:'):])
            if isinstance(mb, dict):
                source_cfg = mb
                template = mb.get('delivery_directive')
    if not isinstance(template, str) or not template.strip():
        return None
    cooldown = source_cfg.get('delivery_directive_cooldown_seconds')
    if isinstance(cooldown, (int, float)) and not isinstance(cooldown, bool) and cooldown > 0 and isinstance(state, dict):
        ts = float(time.monotonic() if now is None else now)
        key = (recipient or '', source_cfg.get('id') or event.get('stream') or '')
        last = state.get(key)
        if last is not None and (ts - last) < float(cooldown):
            return None
        state[key] = ts
    id_field = source_cfg.get('delivery_directive_id_field')
    if isinstance(id_field, str) and id_field:
        msg_id = field(event, id_field)
    else:
        msg_id = reply_tracking.telegram_message_id(event)
        if msg_id is None:
            msg_id = event.get('id')
    if msg_id is None:
        return None
    return template.replace('{id_json}', json.dumps(msg_id)).replace('{id}', str(msg_id))


def matches(subscription, event):
    if event['stream'] == self_wake.STREAM:
        if (event['publisher'] != 'system' or subscription.get('execution')
                or subscription.get('target') != field(event, 'payload.identity')):
            return False
    if not (subscription.get('enabled', True) and subscription['stream'] == event['stream']
            and (not subscription.get('type') or subscription['type'] == event['type'])
            and all(field(event, path) == expected for path, expected in subscription.get('equals', {}).items())):
        return False
    when = subscription.get('when')
    if when is not None:
        from . import system_metrics
        ok, _ = system_metrics.evaluate_when(
            when,
            read_roots=subscription.get('read_roots'),
            forbidden_roots=subscription.get('forbidden_roots'),
            event=event,
        )
        return ok
    return True


def _is_model_facing_subscription(subscription):
    return (
        bool(subscription.get('target'))
        and not subscription.get('sink')
        and not subscription.get('condition')
        and subscription.get('action') not in ('spawn', 'respawn', 'emit')
    )


def _find_conflicting_model_facing_subscription(db, subscription, *, ignore_id=None):
    """Return an existing enabled model-facing subscription for the same (target, execution, stream), if any."""
    if not subscription.get('enabled', True) or not _is_model_facing_subscription(subscription):
        return None
    target = subscription.get('target')
    execution = subscription.get('execution')
    stream = subscription.get('stream')
    sub_id = ignore_id if ignore_id is not None else subscription.get('id')
    for row in dbs.active_subscriptions_for_stream(db, stream):
        if row.get('id') == sub_id:
            continue
        if (
            row.get('stream') == stream
            and row.get('target') == target
            and row.get('execution') == execution
            and _is_model_facing_subscription(row)
        ):
            return row
    return None


class PublicationConflict(ValueError):
    """The operation already belongs to a different immutable publication."""


def publish_tx(db, stream, kind, payload, publisher, operation, causation=None, at=None, dispatch=True, priority=None, _depth=0):
    stream_config = dbs.require(db, 'streams', stream)
    explicit_priority = event_priority.normalize(priority)
    if priority is not None and explicit_priority is None:
        print(f"cointos.service: ignoring unusable event priority={priority!r}; using event_priorities policy", file=sys.stderr)
    request = {'stream': stream, 'type': kind, 'payload': payload, 'publisher': publisher, 'causation': causation}
    if explicit_priority is not None:
        request['priority'] = explicit_priority
    fingerprint = dbs.digest(request)
    row = db.execute('SELECT * FROM events WHERE operation=?', (operation,)).fetchone() if operation else None
    if row:
        if row['fingerprint'] != fingerprint:
            raise PublicationConflict('publication ID reused with different content')
        return dbs.event(row)
    publisher_actor=dbs.get(db,'actors',publisher)
    owner=dbs.get(db,'identities',(publisher_actor or {}).get('identity',publisher))
    if owner:owner=backend_access.bind(db, owner)
    subject_id = (payload.get('identity') or payload.get('parent')) if isinstance(payload, dict) else None
    subject = dbs.get(db, 'identities', subject_id) if subject_id else None
    if not subject and isinstance(payload, dict) and payload.get('execution'):
        source_actor = dbs.get(db, 'actors', payload['execution'])
        if source_actor:
            subject = dbs.get(db, 'identities', source_actor['identity'])
    if subject:subject=backend_access.bind(db, subject)
    inherited=dbs.get(db,'event_labels',causation) if causation else None
    publishing_job=dbs.get(db,'ephemera',publisher) if publisher_actor and publisher_actor.get('ephemeral') else None
    if publishing_job:owner=backend_access.bind(db, publishing_job)
    publishing_station=dbs.get(db,'stations',publishing_job['station']) if (publishing_job and publishing_job.get('station')) else {}
    allowed_provs = spawning.intersect_allowed_providers(publishing_station, stream_config, owner, subject, inherited)
    if disclosure.public_contact_message(db, stream, kind, payload):
        allowed_provs = None
    ident = dbs.identifier('evt')
    row = db.execute('INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) '
                     'VALUES(?,?,?,?,?,?,?,?,?) RETURNING *',
                     (ident, stream, kind, dbs.canonical(payload), publisher, at if at is not None else time.time(),
                      causation, operation, fingerprint)).fetchone()
    event = dbs.event(row)
    labels = {'allowed_providers': allowed_provs} if allowed_provs is not None else {}
    if explicit_priority is not None:
        labels['priority'] = explicit_priority
    dbs.put(db,'event_labels',ident,labels)
    recipient=field(event,stream_config['recipient_field']) if stream_config.get('recipient_field') else None
    if allowed_provs is not None and recipient:
        recipient_job=dbs.get(db,'ephemera',recipient)
        if recipient_job:recipient_job=lifecycle.current_job(db,recipient_job)
        recipient_identity=dbs.get(db,'identities',recipient_job['parent'] if recipient_job else recipient)
        if recipient_identity:
            disclosure.require_route(db,event,recipient_identity['id'],recipient_job['id'] if recipient_job else None)
    lifecycle_origin_job = (
        dbs.get(db, 'ephemera', stream[len('agent.lifecycle.'):])
        if stream.startswith('agent.lifecycle.') else None
    )
    matched_non_model = []
    matched_model_by_recipient = {}
    for subscription in dbs.active_subscriptions_for_stream(db, stream) if dispatch else []:
        if not matches(subscription, event):
            continue
        if lifecycle_origin_job is not None:
            sub_target = subscription.get('target')
            expected_parent = lifecycle_origin_job.get('parent')
            expected_parent_job = lifecycle_origin_job.get('parent_job')
            if expected_parent and sub_target and not sub_target.startswith('sink:') and sub_target != expected_parent:
                continue
            if expected_parent == '__interactive__' and expected_parent_job and subscription.get('execution') != expected_parent_job:
                continue
        if subscription.get('target') == '__interactive__':
            sub_exec = dbs.get(db, 'ephemera', subscription['execution']) if subscription.get('execution') else None
            if not sub_exec or sub_exec.get('driver') == 'external':
                continue
        if allowed_provs is not None and subscription.get('target'):
            disclosure.require_route(db,event,subscription['target'],subscription.get('execution'))
        if _is_model_facing_subscription(subscription):
            recipient_key = (subscription['target'], subscription.get('execution'))
            matched_model_by_recipient.setdefault(recipient_key, []).append(subscription)
        else:
            matched_non_model.append(subscription)
    selected_subscriptions = list(matched_non_model)
    for group in matched_model_by_recipient.values():
        acked = [sub for sub in group if sub.get('require_ack')]
        if acked:
            selected_subscriptions.extend(sorted(acked, key=lambda sub: sub['id']))
        else:
            chosen = min(
                group,
                key=lambda sub: (
                    not bool(sub.get('revive_on_delivery')),
                    sub['id'],
                ),
            )
            selected_subscriptions.append(chosen)
    for subscription in selected_subscriptions:
        if subscription.get('action') == 'emit' and subscription.get('result_stream'):
            if _depth < 8:
                derived_payload = {
                    'source_event': event['id'],
                    'source_stream': event['stream'],
                    'source_type': event['type'],
                    'source_payload': event.get('payload'),
                    **(subscription.get('emit_payload') if isinstance(subscription.get('emit_payload'), dict) else {}),
                }
                publish_tx(
                    db,
                    subscription['result_stream'],
                    subscription.get('result_type') or event['type'],
                    derived_payload,
                    'rule:' + subscription['id'],
                    f"rule:{subscription['id']}:{event['id']}",
                    causation=event['id'],
                    at=event['at'],
                    dispatch=True,
                    priority=explicit_priority,
                    _depth=_depth + 1,
                )
            continue
        delivery = dbs.digest([subscription['id'], event['id']])
        # Acknowledgement is opt-in per subscription. Sink and spawn
        # subscriptions complete through their own receipts, so they never
        # enter the replayable unacked queue.
        ack_required = int(bool(subscription.get('require_ack')) and _is_model_facing_subscription(subscription))
        db.execute('INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,?,?,?)',
                   (delivery, event['id'], subscription.get('target', 'sink:' + subscription.get('sink', '')), subscription['id'], 'pending', None, None))
        if ack_required:
            db.execute('INSERT OR IGNORE INTO delivery_acks(delivery,ack_required) VALUES(?,1)', (delivery,))
        reply_tracking.track_delivery(db, event, subscription)
    return event


def _router(service):
    router = service.get('router')
    if router is None:
        from .router import EventRouter
        router = EventRouter()
        service['router'] = router
    return router


def _notify_event(service, event=None):
    service['event_gen'] = service.get('event_gen', 0) + 1
    _router(service).notify(event)
    for waiter in list(service.get('event_waiters', ())):
        waiter.set()


def set_schedule_state(service, ident, action):
    with dbs.transaction(service['root']) as db:
        source = dbs.require(db, 'sources', ident)
        source['enabled'] = action == 'resume_schedule'
        source['paused'] = action == 'pause_schedule'
        if not source['enabled']:
            db.execute("UPDATE deliveries SET status='cancelled',error=? WHERE status='pending' "
                       "AND EXISTS (SELECT 1 FROM events WHERE events.id=deliveries.event AND publisher=?)",
                       ('schedule paused' if source['paused'] else 'schedule cancelled', 'source:' + ident))
        dbs.put(db, 'sources', ident, source)
        if action == 'cancel_schedule':
            db.execute("DELETE FROM objects WHERE kind='source_status' AND id=?", (ident,))
    if source['enabled'] and service.get('wake'):
        service['wake'].set()
    _notify_sources(service)
    return {key: source[key] for key in ('id', 'enabled', 'paused', 'stream')}


def _notify_sources(service):
    service['source_gen'] = service.get('source_gen', 0) + 1
    for waiter in list(service.get('source_waiters', ())):
        waiter.set()


async def _wait_for_event(service, seen_gen, timeout=15.0, *, streams=(), recipients=(), wildcard=False):
    if service.get('event_gen', 0) != seen_gen or service.get('closing'):
        return True
    use_wildcard = wildcard or (not streams and not recipients)
    router = _router(service)
    with router.subscribe(streams=streams, recipients=recipients, wildcard=use_wildcard) as waiter:
        if service.get('event_gen', 0) != seen_gen or service.get('closing'):
            return True
        return await router.wait(waiter, timeout=timeout)


def _replayed_message(db, sender, body):
    """A send_message retry returns its original publication even after the recipient job was revived."""
    if not body.get('id'):
        return None
    row = db.execute('SELECT * FROM events WHERE operation=?', (body['id'],)).fetchone()
    if not row:
        return None
    prior = dbs.event(row)
    payload = prior.get('payload') or {}
    if (prior.get('type') != 'message.sent' or prior.get('publisher') != sender
            or (sender == chat.ADDRESS and payload.get('dictated', False) != body.get('dictated', False))
            or payload.get('text') != body.get('text') or payload.get('reply_to') != body.get('reply_to')):
        return None

    def origin(address):
        job = dbs.get(db, 'ephemera', address) if isinstance(address, str) else None
        return job.get('origin', job['id']) if job else address

    return prior if origin(payload.get('to')) == origin(body.get('to')) else None


def publish(service, body, publisher='system'):
    if not isinstance(body.get('type'), str) or not body['type']:
        raise ValueError('event type is required')
    stream = body['stream']
    key = dbs.digest([publisher, stream])
    conflict = None
    with dbs.transaction(service['root']) as db:
        try:
            event=publish_tx(db, stream, body['type'], body.get('payload', {}), publisher,
                              body.get('id'), body.get('causation'), body.get('at'),
                              priority=body.get('priority'))
            db.execute("DELETE FROM objects WHERE kind='publication_conflicts' AND id=?", (key,))
        except PublicationConflict as error:
            # The replay check precedes event creation. Commit only the health observation.
            conflict = error
            prior = dbs.get(db, 'publication_conflicts', key) or {}
            dbs.put(db, 'publication_conflicts', key, {'publisher':publisher,'stream':stream,
                'conflicts_since_acceptance':prior.get('conflicts_since_acceptance',0)+1,
                'last_conflict_at':time.time()})
    if conflict is not None:
        raise conflict
    if service.get('wake') is not None:service['wake'].set()
    _notify_event(service, event)
    return event


async def runtime(service, action, body=None):
    return await asyncio.to_thread(runtime_client.call, service['config']['scheduler_url'], service['runtime_token'], action, body)


def init_knowledge(directory):
    return knowledge.initialize(directory)


def tool_token(service, execution):
    return hmac.new(service['token'].encode(), execution.encode(), 'sha256').hexdigest()


def _authenticated_actor(db, service, supplied):
    # Cache only a lookup hint. Deletion/revocation takes effect on the next call.
    hints = service.setdefault('_actor_hints', {})
    fingerprint = hashlib.sha256(supplied.encode()).digest()
    ident = hints.get(fingerprint)
    if ident is not None:
        actor = dbs.get(db, 'actors', ident)
        if actor and hmac.compare_digest(supplied, tool_token(service, actor['execution'])):
            return actor
        hints.pop(fingerprint, None)
    for row in db.execute("SELECT id,json_extract(body,'$.execution') FROM objects WHERE kind='actors'"):
        if hmac.compare_digest(supplied, tool_token(service, row[1])):
            actor = dbs.get(db, 'actors', row[0])
            if actor and actor['execution'] == row[1]:
                if len(hints) >= 512:
                    hints.pop(next(iter(hints)))
                hints[fingerprint] = row[0]
                return actor
    return None


def execution(service, key):
    return 'event_' + dbs.digest([str(service['root']), key])[:32]


def station_binding(service, station, instance_id, private=None, *, lineage=None):
    station = json.loads(json.dumps(station))
    station.pop('id', None)
    for field in ('allowed_providers', 'local_only', 'disclosure_local_only'):
        station.pop(field, None)
    validate_station_fields(station, require_directory=False)
    sandbox_spec = None
    if station.get('sandbox'):
        from cointos_scheduler import sandbox
        sandbox_spec = sandbox.validate(station['sandbox'])
        station['sandbox'] = sandbox_spec
    if sandbox_spec:
        # Zero-awareness sandbox: never expose host repo, global knowledge, or system trees unless explicitly opted in.
        allow_mcp = set(sandbox_spec['allow_mcp'])
        mcp = station.setdefault('mcp', {})
        if 'cointos' in allow_mcp:
            mcp['cointos'] = {'type': 'local', 'command': [sys.executable, '-m', 'cointos.mcp'],
                'timeout': {'execution': 2147483647},
                'environment': {'COINTOS_URL': service['url'], 'COINTOS_TOKEN': tool_token(service, instance_id)}}
        if sandbox_spec.get('expose_system_knowledge'):
            station['knowledge_read'] = list(dict.fromkeys([*station.get('knowledge_read', []),
                *(str(root) for root in knowledge.system_trees().values())]))
        return station
    station['read_paths'] = list(dict.fromkeys([*station.get('read_paths', []), str(Path(__file__).resolve().parents[1])]))
    station['knowledge_read'] = list(dict.fromkeys([*station.get('knowledge_read', []),
        *(str(root) for root in knowledge.system_trees().values())]))
    if lineage is None and service.get('config', {}).get('protected_roots'):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            actor = dbs.get(db, 'actors', instance_id)
        lineage = [actor['identity']] if actor else []
    denied = grants.forbidden_roots(lineage, service.get('config', {}))
    mcp = station.setdefault('mcp', {})
    mcp.pop('cointos', None)
    mcp['cointos'] = {'type': 'local', 'command': [sys.executable, '-m', 'cointos.mcp'],
        'timeout': {'execution': 2147483647},
        'environment': {'COINTOS_URL': service['url'], 'COINTOS_TOKEN': tool_token(service, instance_id)}}
    if private is not None:
        personal = str(Path(private).parent)
        station['knowledge_read'] = list(dict.fromkeys([*station.get('knowledge_read', []), personal]))
        station['knowledge_write'] = list(dict.fromkeys([*station.get('knowledge_write', []), personal]))
    if private is not None and station.get('knowledge', True):
        if station.get('knowledge_project'):
            kp = station['knowledge_project']
            if not isinstance(kp, str) or not (Path(kp).expanduser() / '.knowledge').is_dir():
                raise ValueError('configured knowledge_project has no knowledge tree')
        try:
            global_tree = Path(service['config'].get('global_tree', str(Path.home() / '.knowledge'))).expanduser().resolve(strict=True)
        except OSError as error:
            raise ValueError('configured global_tree does not exist') from error
        mcp['knowledgetrees'] = {'type': 'local', 'command': [str(Path.home() / '.knowledge/.tools/kt-mcp')],
            'environment': {**{key:value for key,value in knowledge.environment(private.parent,global_tree,
                                  project=station.get('knowledge_project',station.get('directory')),
                                  forbidden=[*station.get('forbidden_roots',[]),*denied],
                                  actor=(lineage[0] if lineage else None),
                                  on_demand_roots=station.get('knowledge_on_demand')).items()
                              if key in ('KT_CONFIG','KT_GLOBAL_ROOT','KT_ACCESS_STATE_DIR','KT_ACTOR')},
                            'KT_MCP_PROJECT_DIR': str(private.parent)}}
        station['knowledge_read'] = list(dict.fromkeys([*station.get('knowledge_read', []), str(Path(station.get('knowledge_project', str(private.parent))) / '.knowledge'), str(private.parent), str(global_tree),
            str(Path.home() / '.knowledge/.tools')]))
        station['knowledge_write'] = list(dict.fromkeys([*station.get('knowledge_write', []), str(private), str(global_tree)]))
    if service.get('config', {}).get('protected_roots'):
        if lineage is None:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                actor = dbs.get(db, 'actors', instance_id)
            lineage = [actor['identity']] if actor else []
        grants.validate_station_config(station, lineage, service['config'])
        denied = grants.forbidden_roots(lineage, service['config'])
        if denied:
            station['forbidden_roots'] = list(dict.fromkeys([*station.get('forbidden_roots', []), *denied]))
    return station



async def require_runtime(service):
    capabilities=await runtime(service,'capabilities')
    if capabilities.get('execution_protocol',0)<2 or not {'inject','queue'}<=set(capabilities.get('input_modes',[])):
        raise ValueError('runtime does not support the uniform input protocol')
    if 1 not in capabilities.get('execution_status_versions',[]) or capabilities.get('control_protocol',0)<1:
        raise ValueError('runtime lacks authoritative status/idempotent control protocol')
    return capabilities



def _personal_directory(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('personal_directory must be a nonempty path string')
    path = Path(value).expanduser().resolve()
    if path.exists() and not path.is_dir():
        raise ValueError('personal_directory must be a directory')
    return str(path)


async def identity_create(service, body):
    await require_runtime(service)
    ident = named(body['id'])
    body = spawning.normalize_providers(body)
    has_provider_declaration = 'allowed_providers' in body
    declared_providers = body.pop('allowed_providers', None)
    if 'personal_directory' in body:
        body['personal_directory'] = _personal_directory(body['personal_directory'])
    raw_body = dict(body)
    backends = await runtime(service, 'backends')
    if body['backend'] not in backends:
        raise ValueError('unknown backend')
    backend_location = backends[body['backend']]['location']
    if 'compaction' not in body or body['compaction'] is None:
        compaction = backend_location != 'local'
        body['compaction'] = compaction
    else:
        compaction = event_context.validate_compaction(body['compaction'])
    if 'self_wake' in body and type(body['self_wake']) is not bool:
        raise ValueError('self_wake must be a boolean')
    self_wake.budget(body)
    if 'local_agent_exempt' in body and type(body['local_agent_exempt']) is not bool:
        raise ValueError('local_agent_exempt must be a boolean')
    if not compaction and backend_location != 'local':
        raise ValueError('only local agents may disable compaction')
    if not compaction and body.get('context_reset_threshold') is None:
        body['context_reset_threshold'] = _context_guard_threshold(service)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        old = dbs.get(db, 'identities', ident)
        if old:
            if old['definition'] != body and old['definition'] != raw_body:
                raise ValueError('identity already has different settings')
            if old['state'] == 'active':
                return old
            if old['state'] != 'creating' and old.get('admission')!='creating':
                raise ValueError('identity already exists and is not active')
    if old:
        try:
            await execution_state.snapshot(service,old['instance'],runtime)
        except Exception as error:
            if not lifecycle.not_found(error):raise
        else:
            return await _activate_identity(service,old)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        station = dbs.require(db, 'stations', body['station'])
    station_ap = declared_providers if has_provider_declaration else spawning.intersect_allowed_providers(station)
    if not spawning.backend_permitted(body['backend'], backends[body['backend']], allowed_providers=station_ap):
        raise ValueError('station requires local inference' if spawning.is_local_only(station, body) else 'station provider policy refuses backend: ' + str(body['backend']))
    ceiling = station.get('agent_tools', ['*'])
    allowed = body.get('agent_tools', ceiling)
    if not isinstance(allowed, list) or any(not isinstance(t, str) for t in allowed):
        raise ValueError('agent_tools must be a list of names')
    if '*' not in ceiling and not set(allowed) <= set(ceiling):
        raise ValueError('identity agent tools exceed station grants')
    grants.validate_station_config(station, [ident], service['config'])
    instance = execution(service, 'identity:' + ident)
    folder = event_context.identity_directory(service['root'], {'id': ident, **body})
    # Validate full station binding before mutating durable identity state.
    station_binding(service, station, instance, folder / '.knowledge', lineage=[ident])
    await asyncio.to_thread(event_context.register, folder, body, service['config'].get('global_tree'))
    private = await asyncio.to_thread(init_knowledge, folder)
    record = {'id': ident, 'definition': body, 'instance': instance, 'station': body['station'],
              'backend': body['backend'], 'backend_location': backends[body['backend']]['location'],
              'bootstrap_context': body.get('context', ''),
              'private_tree': str(private), 'publish': body.get('publish', ['*']), 'state': 'active', 'compaction': compaction}
    if 'personal_directory' in body:
        record['personal_directory'] = body['personal_directory']
    payload = _identity_instance_payload(service, record, station)
    with dbs.transaction(service['root']) as db:
        backend_access.create(db, ident, station_ap)
        dbs.put(db, 'actors', instance, {'execution': instance, 'identity': ident, 'ephemeral': False})
        dbs.put(db, 'identities', ident, {**record, 'state': 'creating','admission':'creating'})
    try:
        await runtime(service, 'instances', payload)
    except Exception as error:
        absent = False
        if _is_permanent_rejection(error):
            try:
                await execution_state.snapshot(service,instance,runtime)
            except Exception as probe_error:
                absent = lifecycle.not_found(probe_error)
            else:
                return await _activate_identity(service,record)
        if absent:
            _cleanup_creating_identity(service, ident, instance)
        else:
            with dbs.transaction(service['root']) as db:
                current = dbs.get(db, 'identities', ident)
                if current and current.get('admission', current.get('state')) == 'creating':
                    current['error'] = str(error)
                    dbs.put(db, 'identities', ident, current)
        raise
    return await _activate_identity(service, record)



async def change_backend(service, ident, body):
    """Durable explicit backend/station rebind preserves identity, queued inputs and explicit user holds."""
    if not {'id', 'backend'} <= set(body) or set(body) - {'id', 'backend', 'station'} or not isinstance(body['id'], str) or not body['id']:
        raise ValueError('backend change requires stable id and backend')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        identity = backend_access.bind(db, dbs.require(db, 'identities', ident))
        existing = dbs.get(db, 'backend_changes', body['id'])
        station = dbs.require(db, 'stations', body.get('station', identity['station']))
        in_flight = [item for item in dbs.objects(db, 'backend_changes')
                     if item.get('identity') == ident and item.get('state') == 'applying']
    if existing:
        if existing['identity'] != ident or existing['backend'] != body['backend'] or ('station' in body and existing.get('station') != body['station']):
            raise ValueError('backend operation reused with different settings')
        if existing['state'] == 'applied':
            return identity
        if existing['state'] == 'failed':
            raise ValueError(existing.get('error', 'backend change failed'))
        if existing['state'] == 'superseded':
            raise ValueError('backend change has been superseded')
        backends = await runtime(service, 'backends')
        return await _apply_backend_change(service, existing, backends)
    backends = await runtime(service, 'backends')
    if body['backend'] not in backends:
        raise ValueError('unknown backend')
    grants.validate_station_config(station, [ident], service['config'])
    if 'station' in body:
        station_binding(service, station, identity['instance'], event_context.identity_knowledge(service['root'], identity), lineage=[ident])
    if identity['state'] == 'deleted':
        raise ValueError('deleted identity cannot be rebound')
    if identity['state'] == 'creating':
        raise ValueError('identity creation is still in progress')
    previous_state = (in_flight[-1].get('previous_state', 'active') if in_flight else 'active') if identity['state'] == 'reconfiguring' else identity['state']
    if previous_state not in ('active', 'stopped', 'paused'):
        raise ValueError('binding change requires an eligible identity state')
    rebind_ap = spawning.effective_allowed_providers(identity)
    if not spawning.backend_permitted(body['backend'], backends[body['backend']], allowed_providers=rebind_ap):
        raise ValueError('station requires local inference' if spawning.is_local_only(station, identity) else 'station provider policy refuses backend: ' + str(body['backend']))
    if not identity.get('compaction', True) and backends[body['backend']]['location'] != 'local':
        raise ValueError('hosted backend requires compaction')
    observed = await execution_state.snapshot(service, identity['instance'], runtime)
    if observed['phase'] == 'deleted':
        raise ValueError('deleted identity cannot be rebound')
    if observed['phase'] == 'exhausted' or observed['instance'].get('exhausted'):
        raise ValueError('exhausted execution needs replacement')
    if body['backend'] != identity['backend'] and any(r['state'] in ('running', 'interrupted', 'failed') for r in observed['requests']):
        raise ValueError('resolve unfinished inputs before changing binding')
    with dbs.transaction(service['root']) as db:
        for prior in in_flight:
            prior['state'] = 'superseded'
            prior['superseded_by'] = body['id']
            dbs.put(db, 'backend_changes', prior['id'], prior)
        existing = {'id': body['id'], 'identity': ident, 'instance': identity['instance'],
                    'backend': body['backend'], 'station': station['id'], 'station_explicit': 'station' in body,
                    'previous': identity['backend'], 'previous_station': identity['station'],
                    'previous_state': previous_state, 'state': 'applying'}
        dbs.put(db, 'backend_changes', body['id'], existing)
        identity['state'] = 'reconfiguring'
        dbs.put(db, 'identities', ident, identity)
    return await _apply_backend_change(service, existing, backends)



def configure_identity_flag(service, ident, body, field):
    allowed = {field}
    if field == 'self_wake':
        allowed.add('self_wake_per_day')
    if not isinstance(body, dict) or set(body) - allowed or type(body.get(field)) is not bool:
        raise ValueError(f'configuration requires a boolean {field} and only supported fields')
    if field == 'self_wake':
        self_wake.budget(body)
    value = body[field]
    with dbs.transaction(service['root']) as db:
        identity = dbs.require(db, 'identities', ident)
        if identity.get('state') == 'deleted':
            raise ValueError('deleted identity cannot be configured')
        definition = dict(identity.get('definition') or {})
        definition.update(body)
        identity['definition'] = definition
        dbs.put(db, 'identities', ident, identity)
        config_path = event_context.identity_directory(service['root'], identity) / 'agent.json'
        if config_path.is_file():
            config = json.loads(config_path.read_text())
            config.update(body)
            event_context.atomic(config_path, json.dumps(config, indent=2) + '\n')
        instance = identity.get('instance')
        if field == 'self_wake' and (not value or not self_wake.budget(definition)):
            db.execute("UPDATE deliveries SET status='cancelled',error='self-wake disabled' "
                       "WHERE target=? AND subscription=? AND status='pending' AND request IS NULL",
                       (ident, 'self-wake.' + ident))
    return instance


async def configure_local_agent(service, ident, body):
    instance = configure_identity_flag(service, ident, body, 'local_agent_exempt')
    value = body['local_agent_exempt']
    if instance:
        try:
            await runtime(service, 'instances/' + instance + '/configuration',
                          {'local_agent_exempt': value})
        except Exception as error:
            if not lifecycle.not_found(error):
                raise
    return {'ok': True, 'id': ident, 'local_agent_exempt': value}


async def spawn(service, identity, text, operation, *, condition=None, event=None, station_id=None, evaluation=None, backend=None, include_history=False, previous=None, configuration=None, retained_history=None, start_waiting=False, revival_request=None, parent_job=None, title=None, budget_actor=None, model_choice=None):
    backend = backend or None
    if backend == 'auto':
        backend = None
    station_id = station_id or None
    title = _clean_title(title)
    if (evaluation is not None or condition is not None) and (configuration is None or isinstance(configuration, dict)):
        configuration = {**(configuration or {}), 'notify_parent': False}
    raw_configuration = json.loads(json.dumps(configuration)) if configuration is not None else None
    if parent_job is not None:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            prior_parent = dbs.require(db, 'ephemera', parent_job)
            if prior_parent['parent'] != identity:raise ValueError('parent job belongs to another identity')
            parent_job = prior_parent.get('origin', parent_job)
    ident = execution(service, 'ephemeral:' + (parent_job or identity) + ':' + operation)
    intent = dbs.digest({
        'text': text, 'backend': backend, 'station': station_id, 'configuration': raw_configuration,
        # Legacy callers may still supply this field when replaying an existing operation.
        **({'model_choice': model_choice} if model_choice is not None else {}),
        **({'title': title} if title else {}),
        **({'parent_job':parent_job} if parent_job else {}),
        'condition': condition, 'candidate': event, 'include_history': include_history, 'previous': previous,
        **({'revival':revival_request,'history':retained_history,'start_waiting':start_waiting} if revival_request else {}),
    })
    lock = service.setdefault('spawn_locks', {}).setdefault(ident, asyncio.Lock())
    async with lock:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            parent, stations, parent_record = parentage.resolve(db, identity, parent_job)
            dbs.require(db, 'stations', station_id or parent['station'])
            existing = dbs.get(db, 'ephemera', ident)
        if existing and existing.get('intent'):
            if existing['intent'] != intent:
                raise ValueError('ephemeral operation ID reused with different content')
            if existing.get('admission') == 'accepted':
                return execution_state.job_view(existing, await execution_state.snapshot(service, ident, runtime))
            if existing.get('admission') == 'cancelled':
                raise ValueError('ephemeral job was cancelled before admission')
            if existing.get('input') is not None:
                return await _admit_ephemeral(service, ident, fail_on_hold=True)
            options = existing['options']
            backends = await runtime(service, 'backends')
        else:
            if not existing and parent['state'] in ('stopped', 'deleted'):
                raise ValueError('parent is ' + parent['state'] + '; cannot spawn ephemeral')
            if (budget_actor is not None and service['config'].get('require_explicit_spawn_backend')
                    and (not isinstance(backend, str) or not backend.strip()
                         or backend in ('local_default', 'hosted_default', 'hosted_fast', 'hosted_smart'))):
                raise ValueError('choose an exact backend ID from list_backends for the target station')
            # Use cached dashboard telemetry only; never add a blocking network
            # call to the spawn critical path.
            resources = None
            cached_telemetry = service.get('dashboard_telemetry')
            if cached_telemetry:
                try:
                    resources = from_telemetry(cached_telemetry[1])
                except Exception:
                    resources = None
            backends = await runtime(service, 'backends')
            if budget_actor is not None:
                visible_backends = spawning.agent_backends(service['config'], backends)
                if isinstance(backend, str) and backend in backends and backend not in visible_backends:
                    raise ValueError('backend is reserved for existing executions or operator use; choose an ID from list_backends')
                backends = visible_backends
            options = spawning.resolve(
                service['config'], parent, stations, backends,
                backend=backend, station_id=station_id, configuration=raw_configuration,
                text=text, title=title or '', resources=resources,
            )
            if budget_actor is not None and options['backend_location'] == 'hosted' and backend != options['backend']:
                raise ValueError('choose an exact hosted backend from list_backends')
            if evaluation is not None or condition is not None:
                options['notify_parent'] = False
            if identity != '__interactive__':
                owner_config = event_context.identity_directory(service['root'], parent) / 'agent.json'
                if owner_config.exists():
                    standing = json.loads(owner_config.read_text()).get('child_instructions', '')
                    if not isinstance(standing, str):
                        raise ValueError('child_instructions must be text')
                    if standing.strip():
                        options['child_instructions'] = standing.strip()
        selected_backend = options['backend']
        if isinstance(event, dict) and event.get('id'):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                info = backends[selected_backend]
                if not disclosure.readable(db, event, info['location'], spawning.backend_provider(selected_backend, info)):
                    raise ValueError('event provider policy refuses disclosure to selected backend')
        station = options['station']
        compaction = options['compaction']
        resolved_configuration = {**options['policy'], 'compaction': compaction}
        origin = ident
        inherited_name = None
        inherited_title = None
        if previous:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                predecessor = dbs.require(db, 'ephemera', previous)
            if predecessor['parent'] != identity or predecessor.get('parent_job') != parent_job:
                raise ValueError('job predecessor belongs to another identity')
            origin = predecessor.get('origin', previous)
            inherited_name = predecessor.get('name')
            inherited_title = predecessor.get('title')
        effective_title = title or inherited_title or (_derive_title(text) if evaluation is None and condition is None else None)
        fingerprint = dbs.digest({
            'text': text, 'backend': selected_backend, 'station': station['id'],
            **({'title': effective_title} if effective_title else {}),
            'condition': condition, 'candidate': event, 'include_history': include_history,
            **({'previous': previous} if previous else {}),
            **({'configuration': resolved_configuration} if resolved_configuration else {}),
        })
        if existing and not existing.get('intent'):
            if existing.get('fingerprint') != fingerprint:
                raise ValueError('ephemeral operation ID reused with different content')
            if existing.get('state') != 'creating':
                return execution_state.job_view(existing, await execution_state.snapshot(service, ident, runtime))
        # Validate station/protected-root grants and event_history BEFORE committing any durable state.
        binding = station_binding(service, station, ident, lineage=[identity])
        if 'cointos' not in binding.get('mcp', {}) or (
            binding.get('sandbox') and 'cointos' not in binding['sandbox']['allow_mcp']
        ):
            raise ValueError('explicit job completion requires the station to allow the CointOS MCP')
        folder = service['root'] / 'ephemera' / origin
        definition = {'id': origin, 'context': options['instructions'], **resolved_configuration}
        if not compaction:
            definition.update(context_control.job_defaults(service['config']))
        ancestors=parentage.chain(identity, parent_record)
        guidance=spawning.job_guidance(parent_job or identity)
        definition['context'] += guidance
        if options['parent_knowledge'] != 'none':
            definition['context'] += '\n\nYou have ' + options['parent_knowledge'] + ' access to your parent knowledge tree through parent: leaf addresses using knowledgetrees.read(address="parent:..."). Your own tree uses local:. Read common guidance as needed; parent instructions are reference material, not your job identity.'
        if include_history:
            history_folder = folder if previous else (service['root']/'ephemera'/parent_job if parent_job else event_context.identity_directory(service['root'], parent))
            parent_config, _ = await asyncio.to_thread(event_context.configuration, history_folder, service['config'].get('global_tree'))
            setting = parent_config.get('event_history')
            if setting is None:
                raise ValueError('parent has no event-history policy to delegate')
            definition['event_history'] = setting
        request_id = existing['request'] if existing else 'job_' + dbs.digest([ident, 'initial'])[:32]
        created_at = existing['created_at'] if existing else time.time()
        events, delivered_ids = [], None
        latest = []
        if include_history:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                location = options['backend_location']
                # Preserve the synthetic job sequence even when the last visible
                # event lies outside the parent's selected streams.
                for row in db.execute('SELECT * FROM events ORDER BY seq DESC'):
                    item = dbs.event(row)
                    if disclosure.readable(db, item, location):
                        latest.append(item)
                        break
                delivered_ids = event_context.delivered_event_ids(db, identity)
                if parent_job:
                    delivered_ids |= event_context.delivered_event_ids(
                        db, identity, execution=parent_job, origin=parent_record.get('origin') if parent_record else None
                    )
                if latest:
                    events = event_context.history_events(db, setting, delivered_ids, latest[0]['seq'], location, None)
        current = _idempotent_job_event(folder, request_id, identity, text, latest, created_at)
        projection = await asyncio.to_thread(
            event_context.packet, folder, definition, events, current,
            service['config'].get('global_tree'), delivered_ids=delivered_ids, flag_identity=identity if include_history else None, job_root=service['root'],
        )
        if guidance not in projection['context']['instructions']:
            projection['context']['instructions']+=guidance
        if options.get('child_instructions'):
            projection['context']['instructions'] += '\n\nStanding child instructions:\n' + options['child_instructions']
        projection['context']['preserve_native_history'] = compaction
        job_request = {'id': request_id, **projection, 'text': text, 'mode': 'inject'}
        record = {
            'id': ident, 'fingerprint': fingerprint, 'intent': intent, 'options': options,
            'backend': selected_backend, 'backend_location': options['backend_location'],
            'backend_explicit': backend is not None, 'station_explicit': station_id is not None,
            'raw_configuration': raw_configuration,
            'parent_knowledge': options['parent_knowledge'], 'notify_parent': options['notify_parent'],
            'parent': identity, 'origin': origin, 'include_history': include_history,
            'ancestors':ancestors, **({'parent_job':parent_job} if parent_job else {}),
            **({'lifecycle_initialized': True} if previous else {}),
            'operation': operation, 'admission': 'creating', 'completion':'explicit',
            'compaction': compaction, 'condition': condition, 'candidate': event,
            'station': station['id'], **({'previous': previous} if previous else {}),
            'created_at': created_at, 'request': request_id, 'input': job_request,
            **({'title': effective_title} if effective_title else {}),
            **({'name': inherited_name} if inherited_name else {}),
            **({'revival_request':revival_request,'history':retained_history,'start_waiting':start_waiting} if revival_request else {}),
        }
        with dbs.transaction(service['root']) as db:
            old = dbs.get(db, 'ephemera', ident)
            if old:
                if not old.get('intent') and old.get('fingerprint') != fingerprint:
                    raise ValueError('ephemeral operation ID reused with different content')
                old['input'] = old.get('input') or job_request
                record = old
            if not record.get('name'):
                taken = {row[0] for row in db.execute(
                    "SELECT json_extract(body,'$.name') FROM objects WHERE kind='ephemera'") if row[0]}
                record['name'] = names.invent(taken)
            if evaluation is not None:
                dbs.put(db, 'evaluations', ident, dbs.get(db, 'evaluations', ident) or {**evaluation, 'id': ident})
            policy = backend_access.create_child(db, origin, parent_record or parent)
            if not spawning.backend_permitted(selected_backend, backends[selected_backend], allowed_providers=policy['providers']):
                raise ValueError('current agent backend policy refuses child backend')
            options.pop('allowed_providers', None)
            dbs.put(db, 'ephemera', ident, record)
            if revival_request:lifecycle.bind_job_successor(db,previous,ident)
            job_lifecycle.ensure(db, record)
            dbs.put(db, 'actors', ident, {'execution': ident, 'identity': identity, 'ephemeral': True})
            lifecycle.ensure_job_message_inbox(db,record)
            ensure_system_subscriptions(db,record,ephemeral=True)
        return await _admit_ephemeral(service, ident, fail_on_hold=True)



def wake_viewer(service, record):
    """Opening a desktop viewer observes a wake; it never gates agent execution."""
    profile=service['config'].get('viewer_profile')
    if not profile or record['kind'] not in ('request.accepted','request.running'):return
    event_at = record.get('at')
    if isinstance(event_at, (int, float)) and (time.time() - float(event_at)) > 60.0:
        return
    owner=record['owner']
    tasks=service.setdefault('viewer_tasks',{})
    if owner in tasks:return
    with contextlib.closing(dbs.reader(service['root'])) as db:
        actor=dbs.get(db,'actors',owner)
        if not actor:return
        if actor['ephemeral']:
            eph=dbs.get(db,'ephemera',owner)
            if not eph or eph.get('state') in TERMINAL_JOB_PHASES or eph.get('driver')=='external':
                return
        else:
            identity=dbs.get(db,'identities',actor['identity'])
            if not identity or identity['state']!='active' or identity['instance']!=owner:return
    command=[sys.executable,'-m','cointos.trial','tui','--profile',profile,
             '--identity',actor['identity'],'--popup','--if-closed']
    if actor['ephemeral']:command+=['--job',owner]
    async def show():
        try:
            process=await asyncio.create_subprocess_exec(*command,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
            _,error=await process.communicate()
            with dbs.transaction(service['root']) as db:
                dbs.put(db,'service_status','viewer.'+owner,{'ok':process.returncode==0,
                    'error':error.decode(errors='replace') if process.returncode else None,'at':time.time()})
        except Exception as error:
            with dbs.transaction(service['root']) as db:
                dbs.put(db,'service_status','viewer.'+owner,{'ok':False,'error':str(error),'at':time.time()})
        finally:tasks.pop(owner,None)
    tasks[owner]=asyncio.create_task(show())


def _delivery_addressed_to(row, subscription, actor):
    """Acknowledged authority follows the subscription's receiving execution."""
    execution = actor.get('execution')
    if subscription.get('execution'):
        return bool(execution) and execution == subscription['execution']
    if row['target'] == '__interactive__':
        return bool(execution) and execution == subscription.get('execution')
    if actor.get('external') or actor.get('ephemeral'):
        return False
    return bool(actor.get('identity')) and actor['identity'] == row['target']


def ack_event(service, actor, body):
    """Acknowledge one subscription's delivered event, or a list of them."""
    values = body.get('delivery_id', body.get('delivery_ids', body.get('id')))
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list) or not values or any(not isinstance(value, str) or not value for value in values):
        raise ValueError('delivery_id must be a non-empty string or a non-empty list of strings')
    results = []
    with dbs.transaction(service['root']) as db:
        for delivery_id in dict.fromkeys(values):
            row = db.execute('SELECT d.*, a.acked_at FROM deliveries d '
                             'LEFT JOIN delivery_acks a ON a.delivery=d.id WHERE d.id=?',
                             (delivery_id,)).fetchone()
            if row is None:
                raise ValueError('unknown delivery: ' + delivery_id)
            subscription = dbs.get(db, 'subscriptions', row['subscription'])
            if subscription is None:
                raise ValueError('delivery subscription no longer exists: ' + delivery_id)
            if not _delivery_addressed_to(row, subscription, actor):
                raise ValueError('delivery belongs to another agent: ' + delivery_id)
            if row['acked_at'] is not None:
                results.append({'delivery_id': delivery_id, 'status': 'already_acked'})
                continue
            db.execute('INSERT INTO delivery_acks(delivery,ack_required,acked_at,ack_execution) '
                       'VALUES(?,0,?,?) ON CONFLICT(delivery) DO UPDATE SET '
                       'acked_at=excluded.acked_at,ack_execution=excluded.ack_execution',
                       (delivery_id, time.time(), actor.get('execution')))
            results.append({'delivery_id': delivery_id, 'status': 'acked'})
    acked = [item['delivery_id'] for item in results if item['status'] == 'acked']
    return {'acknowledged': acked, 'acked': acked, 'deliveries': results}


def _ack_envelope(request, delivery_id):
    """Make the ack token visible in the delivered event without mutating the event."""
    if request.get('delivery_id') == delivery_id:
        return request
    request['delivery_id'] = delivery_id
    line = ('Delivery ' + delivery_id + ': call ack_event(delivery_id="' + delivery_id
            + '") after processing this event so it is not replayed.')
    text = request.get('text')
    request['text'] = (text + '\n\n' + line) if isinstance(text, str) and text else line
    if isinstance(request.get('context'), dict):
        request['context']['delivery_id'] = delivery_id
    return request


def _delivery_recipient(db, row, subscription):
    """The execution currently responsible for a subscription, if any."""
    if subscription.get('execution'):
        job = dbs.get(db, 'ephemera', subscription['execution'])
        if job is None:
            return None
        try:
            return lifecycle.current_job(db, job)['id']
        except (KeyError, ValueError):
            return subscription['execution']
    if row['target'] == '__interactive__':
        return subscription.get('execution')
    identity = dbs.get(db, 'identities', row['target'])
    if identity is None or identity.get('state') != 'active':
        return None
    return identity.get('instance')


def replay_unacked(service, *, restart=False):
    """Requeue delivered-but-unacknowledged deliveries for a new/restarted execution."""
    if not restart and not service.get('ack_replay_pending'):
        # Cheap path: no unacked deliveries means nothing to consider.
        with contextlib.closing(dbs.reader(service['root'])) as db:
            row = db.execute("SELECT 1 FROM deliveries d JOIN delivery_acks a ON a.delivery=d.id "
                             "WHERE a.ack_required=1 AND a.acked_at IS NULL AND d.status='accepted' LIMIT 1").fetchone()
        if row is None:
            return 0
    restarted = bool(restart or service.pop('ack_replay_pending', False))
    requeued = 0
    with dbs.transaction(service['root']) as db:
        rows = [dict(item) for item in db.execute(
            "SELECT d.*, a.ack_execution, a.replay FROM deliveries d JOIN delivery_acks a ON a.delivery=d.id "
            "WHERE a.ack_required=1 AND a.acked_at IS NULL AND d.status='accepted' ORDER BY d.rowid")]
        for row in rows:
            subscription = dbs.get(db, 'subscriptions', row['subscription'])
            if subscription is None or not subscription.get('enabled', True):
                continue
            recipient = _delivery_recipient(db, row, subscription)
            if recipient is None:
                continue
            if not restarted and row.get('ack_execution') == recipient:
                continue
            # A fresh request ID forces real redelivery even if the old
            # execution still retains the previous input and request NULL
            # rebuilds the projection for the new execution.
            db.execute("UPDATE deliveries SET status='pending',request=NULL,error=NULL WHERE id=?", (row['id'],))
            db.execute("UPDATE delivery_acks SET replay=COALESCE(replay,0)+1 WHERE delivery=?", (row['id'],))
            requeued += 1
    return requeued


def _context_guard_threshold(service):
    value = (service.get('config') or {}).get('context_guard_threshold', 0.80)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 < value <= 1):
        return 0.80
    return float(value)


async def _context_guard_state(service, subject, recipient, threshold=None):
    guard = _context_guard_threshold(service)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        threshold = guard
    return await context_control.assess(service, subject, recipient, min(guard, threshold), runtime)


async def _hold_injection_for_context(service, row, recipient, held):
    await context_control.notify(service, held, runtime)


class DeliveryHeld(ValueError):
    """An explicit hold prevented admission; no flood slot was consumed."""


# A context-guard hold keeps the full payload queued instead of admitting it.
# It is a successful deferral, not a delivery failure, but the caller still has
# to record bounded backoff so a large held backlog is not re-evaluated on
# every tick.
CONTEXT_GUARD_HELD = object()


def _context_guard_cache_seconds(service):
    value = (service.get('config') or {}).get('context_guard_cache_seconds', 5.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 5.0
    return float(value)


async def deliver(service, row):
    lock = service.setdefault('context_rollover_locks', {}).setdefault(row['target'], asyncio.Lock())
    async with lock:
        return await _deliver(service, row)


async def _deliver(service, row):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        configured = dbs.get(db, 'subscriptions', row['subscription'])
        if configured is not None and configured.get('sink'):
            event = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (row['event'],)).fetchone())
    if configured is None:
        with dbs.transaction(service['root']) as db:
            db.execute("UPDATE deliveries SET status='cancelled',error='subscription removed' WHERE id=?", (row['id'],))
        return
    if configured.get('sink'):
        return await transports.deliver(service, row, configured, event, publish_tx)
    if configured.get('action')=='spawn':
        if configured.get('standalone'):
            from . import scheduled_ephemera
            with contextlib.closing(dbs.reader(service['root'])) as db:
                event=dbs.event(db.execute('SELECT * FROM events WHERE id=?',(row['event'],)).fetchone())
                sj=dbs.get(db,'scheduled_jobs',configured.get('scheduled_job',''))
            if sj and (sj.get('paused') or not sj.get('enabled',True)):
                raise DeliveryHeld('scheduled job is paused; delivery retained')
            child=await scheduled_ephemera.spawn_standalone(service,configured['job'],'scheduled:'+event['id'],runtime,execution,station_binding)
            with dbs.transaction(service['root']) as db:
                db.execute("UPDATE deliveries SET status='accepted',request=?,error=NULL WHERE id=?",(dbs.canonical({'job':child['id']}),row['id']))
            return
        with contextlib.closing(dbs.reader(service['root'])) as db:
            identity=dbs.require(db,'identities',row['target'])
            event=dbs.event(db.execute('SELECT * FROM events WHERE id=?',(row['event'],)).fetchone())
        if identity['state'] in EXPLICIT_HOLD_STATES:
            raise DeliveryHeld('identity hold prevents scheduled job admission')
        if identity['state'] != 'active':raise ValueError('identity admission is still reconciling; delivery retained')
        job=configured['job']
        configuration={'instructions':'You are an ephemeral agent assigned a scheduled job. '+job.get('name',''),'notify_parent':True,
                       **job.get('configuration',{})}
        child=await spawn(service,identity['id'],job['brief'],'scheduled:'+event['id'],backend=job.get('backend'),station_id=job.get('station_id'),include_history=job.get('include_event_history',False),configuration=configuration)
        with dbs.transaction(service['root']) as db:
            db.execute("UPDATE deliveries SET status='accepted',request=?,error=NULL WHERE id=?",(dbs.canonical({'job':child['id']}),row['id']))
        return
    if configured.get('action') == 'respawn':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            event = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (row['event'],)).fetchone())
        return await lifecycle.respawn(service, row, event, configured, runtime, spawn, station_binding, execution)
    if row['target'] == '__interactive__':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            sub = dbs.get(db, 'subscriptions', row['subscription'])
            sub_exec = dbs.get(db, 'ephemera', sub['execution']) if sub and sub.get('execution') else None
        if not sub_exec or sub_exec.get('driver') == 'external':
            with dbs.transaction(service['root']) as db:
                db.execute("UPDATE deliveries SET status='cancelled',error='external interactive session consumes inbox directly' WHERE id=?", (row['id'],))
            return
    with contextlib.closing(dbs.reader(service['root'])) as db:
        subscription=dbs.require(db,'subscriptions',row['subscription'])
        standalone_target = (row['target'] in ('__standalone__', '__interactive__') and bool(subscription.get('execution')))
        ephemeral=dbs.require(db,'ephemera',subscription['execution']) if subscription.get('execution') else None
        if standalone_target:
            identity={'id':row['target'],'state':'active','instance':subscription['execution'],
                      'backend_location':(ephemeral or {}).get('backend_location','hosted'),
                      'provider':(ephemeral or {}).get('provider'),
                      'station':(ephemeral or {}).get('station'),'definition':{}}
        else:
            identity=dbs.require(db,'identities',row['target'])
        event=dbs.event(db.execute('SELECT * FROM events WHERE id=?',(row['event'],)).fetchone())
        event_labels = dbs.get(db, 'event_labels', event['id']) or {}
        delivery_priority = event_priority.for_event(
            event, service.get('config'), event_labels.get('priority')
        )
        prior_request = json.loads(row['request']) if row['request'] else None
        replay_count = row.get('replay') or 0
        request_id = 'delivery_' + row['id'] + (':replay:' + str(replay_count) if replay_count else '')
        request=prior_request if prior_request else {
            'id':request_id,'text':dbs.canonical({'identity':{'id':ephemeral['id'] if standalone_target else identity['id']},'event':event})}
        if not subscription.get('condition'):
            request['event_priority'] = delivery_priority
        recipient=subscription.get('execution',identity['instance'])
        if ephemeral:
            ephemeral = lifecycle.current_job(db, ephemeral)
            recipient = ephemeral['id']
            ephemeral_hereditary_held = bool(_active_hereditary_holds(db, ephemeral['parent'], ephemeral.get('parent_job')))
        else:
            ephemeral_hereditary_held = False
    held_snapshots = service.get('_batch_held_snapshots') if not prior_request else None
    if ephemeral and held_snapshots is not None and recipient in held_snapshots:
        initial_observed = held_snapshots[recipient]
    else:
        initial_observed = await execution_state.snapshot(service, recipient, runtime) if ephemeral else None
    if ephemeral:
        if identity['state'] in ('stopped', 'deleted'):
            raise DeliveryHeld('identity is inactive; delivery retained')
        if identity['state'] not in ('active', 'paused'):
            raise ValueError('identity admission is still reconciling; delivery retained')
        if ephemeral_hereditary_held:
            raise DeliveryHeld('job is explicitly paused; delivery retained')
    else:
        if identity['state'] in EXPLICIT_HOLD_STATES:
            raise DeliveryHeld('identity is inactive; delivery retained')
        if identity['state'] != 'active':
            raise ValueError('identity admission is still reconciling; delivery retained')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        target = identity if standalone_target else dbs.require(db,'identities',identity['id'])
        target_location=disclosure.execution_location(db,target,recipient if ephemeral else None)
        target_provider=disclosure.execution_provider(db,target,recipient if ephemeral else None)
        ev_allowed = disclosure.event_allowed_providers(db, event)
        if ev_allowed is not None and standalone_target:
            if not disclosure.readable(db, event, target_location, target_provider):
                raise ValueError('restricted event cannot be delivered to unauthorized standalone ephemeral')
    observed = initial_observed
    if prior_request and not subscription.get('condition'):
        original_recipient=request.get('_recipient',recipient)
        accepted, observed = await _reconcile_accepted_delivery(service, row['id'], original_recipient, request['id'])
        if accepted:
            return
        if original_recipient != recipient:
            observed=None
    if not ephemeral and not standalone_target and reply_tracking.is_escalation_event(event):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            already_resolved = reply_tracking.escalation_resolved(db, identity['id'], event)
        if already_resolved:
            with dbs.transaction(service['root']) as db:
                db.execute(
                    "UPDATE deliveries SET status='cancelled',error='escalation already resolved' "
                    "WHERE id=? AND status IN ('pending','admitting')",
                    (row['id'],),
                )
            return
    if ephemeral:
        if observed is None:
            observed = await execution_state.snapshot(service, recipient, runtime)
        ephemeral_phase = execution_state.job_view(ephemeral, observed)['state']
        if ephemeral_phase in ('complete','failed') and subscription.get('revive_on_delivery'):
            try:
                revived=await revive_ephemeral(service,ephemeral['parent'],{'id':ephemeral['id'],'operation':'delivery:'+row['id']})
            except RevivalUnavailable as error:
                with dbs.transaction(service['root']) as db:
                    db.execute("UPDATE deliveries SET status='undeliverable',error=? WHERE id=?",(str(error),row['id']))
                return
            recipient=revived['id']
            with contextlib.closing(dbs.reader(service['root'])) as db:ephemeral=dbs.require(db,'ephemera',recipient)
            observed=revived['runtime_status']
            ephemeral_phase=observed['phase']
        if ephemeral_phase == 'exhausted':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                exhaustion_sub = dbs.get(db, 'subscriptions', 'exhaustion.' + ephemeral.get('origin', recipient))
            if exhaustion_sub and exhaustion_sub.get('enabled', True):
                raise ValueError('ephemeral is exhausted; waiting for replacement')
            with dbs.transaction(service['root']) as db:
                db.execute("UPDATE deliveries SET status='undeliverable',error='ephemeral has ended' WHERE id=?",(row['id'],))
            return
        if ephemeral_phase in ('paused', 'stopped'):
            if held_snapshots is not None:
                held_snapshots[recipient] = observed
            raise DeliveryHeld(f'job is explicitly {ephemeral_phase}; delivery retained')
        if ephemeral_phase in TERMINAL_JOB_PHASES:
            with dbs.transaction(service['root']) as db:
                db.execute("UPDATE deliveries SET status='undeliverable',error='ephemeral has ended' WHERE id=?",(row['id'],))
            return
    projection_folder=service['root']/'ephemera'/ephemeral.get('origin',recipient) if ephemeral else event_context.identity_directory(service['root'], identity)
    projection_config = None
    if not subscription.get('condition') and event_context.immediate_message(event) is None:
        # A committed context transition outranks cached low-usage observations,
        # compaction settings and delivery modes until its continuation is admitted.
        guard_subject = ephemeral if ephemeral else identity
        with dbs.transaction(service['root']) as db:
            control = context_control.current(db, guard_subject, recipient)
        if control['state'] in context_control.HELD:
            await _hold_injection_for_context(service, row, recipient, control)
            return CONTEXT_GUARD_HELD
        # One guard classification per recipient per batch: a large held backlog
        # must not issue telemetry/backend/status round trips or repeat the
        # projection-config read for every queued row.
        guard_cache = service.get('_batch_guard_cache')
        cached_guard = guard_cache.get(recipient) if guard_cache is not None else None
        if cached_guard is not None and time.monotonic() < cached_guard['until']:
            projection_config = cached_guard['config']
            held = cached_guard['held']
            if cached_guard.get('observed') is not None:
                observed = cached_guard['observed']
        else:
            projection_config, _ = await asyncio.to_thread(
                event_context.configuration, projection_folder, service['config'].get('global_tree'))
            guard_subject = ephemeral if subscription.get('execution') else identity
            guard_compaction = projection_config.get('compaction', guard_subject.get('compaction', True))
            held = None
            guard_observed = None
            if guard_compaction is False:
                # Non-compacting agents cannot shed history: stop delivering full payloads
                # near the limit so the current turn can yield instead of overflowing.
                guard_observed = observed
                if guard_observed is None or (ephemeral and guard_observed['instance'].get('id') != recipient):
                    guard_observed = await execution_state.snapshot(service, recipient, runtime)
                held = await _context_guard_state(service, guard_subject, recipient,
                                                  threshold=projection_config.get('context_reset_threshold'))
            if guard_cache is not None:
                guard_cache[recipient] = {
                    'until': time.monotonic() + _context_guard_cache_seconds(service),
                    'config': projection_config, 'held': held, 'observed': guard_observed,
                }
            if guard_observed is not None:
                observed = guard_observed
        if held is not None:
            await _hold_injection_for_context(service, row, recipient, held)
            return CONTEXT_GUARD_HELD
    if not prior_request and not subscription.get('condition'):
        delivered_ids = set()
        folder = projection_folder
        if ephemeral:
            definition = json.loads((folder / 'agent.json').read_text())
            projection = await asyncio.to_thread(
                context_control.job_packet, service, ephemeral, definition, event)
        else:
            def observations(setting):
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    delivered_ids.update(event_context.delivered_event_ids(db, identity['id']))
                    return event_context.history_events(db, setting, delivered_ids, event['seq'],
                                                        target_location, target_provider)
            projection = await asyncio.to_thread(
                event_context.packet, folder, identity['definition'], observations, event,
                service['config'].get('global_tree'), delivered_ids=delivered_ids,
                job_root=service['root'], flag_identity=identity['id'])
        request.update(projection)
        with contextlib.closing(dbs.reader(service['root'])) as db:
            stream_config = dbs.get(db, 'streams', event['stream']) or {'id': event['stream']}
            directive = delivery_directive(
                stream_config, event, db=db, persistent=not ephemeral,
                state=service.setdefault('delivery_directive_at', {}),
                recipient=identity['id'],
            )
        if directive and isinstance(request.get('text'), str) and directive not in request['text']:
            request['text'] = request['text'] + '\n\n' + directive
    if subscription.get('condition'):
        condition = subscription['condition']
        text = ('Evaluate whether the following plain-English condition has occurred. Inspect evidence using your granted tools. '
                'Report confirmed, not_met or indeterminate with report_evaluation and evidence references. Do not wake the target yourself.\n'
                + dbs.canonical({'condition': condition, 'candidate': event}))
        result = await spawn(service, identity['id'], text, row['id'], condition=condition, event=event,
                             station_id=subscription.get('evaluator_station'), evaluation={
                                 'delivery': row['id'], 'target': identity['id'], 'condition': condition,
                                 'candidate': event['id'], 'stream': subscription['result_stream'],
                                 'type': subscription.get('result_type', 'condition.confirmed'), 'outcome': 'pending'},
                             backend=subscription.get('evaluator_backend'),parent_job=recipient if ephemeral else None)
        with dbs.transaction(service['root']) as db:
            evaluation = dbs.get(db, 'evaluations', result['id']) or {'id': result['id'], 'delivery': row['id'],
                'target': identity['id'], 'condition': condition, 'candidate': event['id'],
                'stream': subscription['result_stream'], 'type': subscription.get('result_type', 'condition.confirmed'), 'outcome': 'pending'}
            dbs.put(db, 'evaluations', result['id'], evaluation)
            if evaluation['outcome'] == 'pending':
                db.execute('UPDATE deliveries SET status=?,error=NULL WHERE id=?', ('evaluating', row['id']))
    else:
        folder=projection_folder
        config = projection_config
        if config is None:
            config, _ = await asyncio.to_thread(event_context.configuration, folder, service['config'].get('global_tree'))
        if 'mode' not in request:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                stream_config = dbs.require(db, 'streams', event['stream'])
            mode = event_context.delivery_mode(config, stream_config, subscription)
            # System unhandled-reply reminders must never inject/abort an active
            # prefill or turn that is trying to answer the user.
            if reply_tracking.is_escalation_event(event):
                mode = 'queue'
            request['mode'] = mode
        status=observed if observed is not None and (not ephemeral or observed['instance'].get('id')==recipient) else await execution_state.snapshot(service,recipient,runtime)
        awaiting=bool(status['instance'].get('awaiting_event'))
        if awaiting:request['mode']='inject'
        with dbs.transaction(service['root']) as db:
            current=db.execute('SELECT status,request FROM deliveries WHERE id=?',(row['id'],)).fetchone()
            if current['status'] not in ('pending', 'admitting'):return
            if not ephemeral and not standalone_target and reply_tracking.escalation_resolved(db, identity['id'], event):
                db.execute(
                    "UPDATE deliveries SET status='cancelled',error='escalation already resolved' WHERE id=?",
                    (row['id'],),
                )
                return
            current_identity = identity if standalone_target else dbs.require(db,'identities',identity['id'])
            parent_blocked = (
                current_identity['state'] in ('stopped', 'deleted')
                if ephemeral else current_identity['state'] in EXPLICIT_HOLD_STATES
            )
            if parent_blocked:
                raise DeliveryHeld('identity is inactive; delivery retained')
            if ephemeral:
                ephemeral = lifecycle.current_job(db, dbs.require(db, 'ephemera', recipient))
                recipient = ephemeral['id']
            else:
                identity = current_identity
                recipient = identity['instance']
            if current['request']:
                cached=json.loads(current['request'])
                if 'mode' in cached:request=cached
            if awaiting:request['mode']='inject'
            request['_recipient']=recipient
            if subscription.get('require_ack'):_ack_envelope(request, row['id'])
            db.execute("UPDATE deliveries SET request=?,status='admitting' WHERE id=?",(dbs.canonical(request),row['id']))
        try:
            subject=ephemeral if subscription.get('execution') else identity
            desired_compaction=config.get('compaction',subject.get('compaction',True))
            if desired_compaction!=subject.get('compaction',True):
                await runtime(service,'instances/'+recipient+'/configuration',{'compaction':desired_compaction})
                with dbs.transaction(service['root']) as db:
                    kind='ephemera' if subscription.get('execution') else 'identities'
                    current=dbs.require(db,kind,subject['id']);current['compaction']=desired_compaction;dbs.put(db,kind,subject['id'],current)
            admission = {key:value for key,value in request.items() if key!='_recipient'}
            admission['allowed_providers'] = sorted(ev_allowed) if ev_allowed is not None else None
            if observed is not None:admission['expected_backend'] = observed['instance'].get('backend')
            await runtime(service, 'instances/' + recipient + '/inputs', admission)
        except BaseException as error:
            with dbs.transaction(service['root']) as db:
                db.execute(
                    "UPDATE deliveries SET status=CASE WHEN status='admitting' THEN 'pending' ELSE status END,error=? WHERE id=?",
                    (str(error) or type(error).__name__, row['id']),
                )
            raise
        with dbs.transaction(service['root']) as db:
            db.execute('UPDATE deliveries SET status=?,error=NULL WHERE id=?', ('accepted', row['id']))
            if subscription.get('require_ack'):
                db.execute('INSERT INTO delivery_acks(delivery,ack_required,ack_execution) VALUES(?,1,?) '
                           'ON CONFLICT(delivery) DO UPDATE SET ack_required=1,ack_execution=excluded.ack_execution',
                           (row['id'], recipient))



async def revive_ephemeral(service, identity, body):
    requested=body['id'];operation=body['operation'];text=body.get('text')
    if not isinstance(operation,str) or not operation:raise ValueError('revival needs a stable operation ID')
    if text is not None and (not isinstance(text,str) or not text.strip()):raise ValueError('revival text must be nonempty')
    intent={'id':requested,'text':text}
    with contextlib.closing(dbs.reader(service['root'])) as db:
        original=dbs.require(db,'ephemera',requested)
        if original['parent']!=identity:raise ValueError('ephemeral job belongs to another identity')
        origin=job_lifecycle.job_origin(original)
        ident=execution(service,'ephemeral:'+(original.get('parent_job') or identity)+':revive:'+operation)
    lock=service.setdefault('spawn_locks',{}).setdefault('revive:'+origin,asyncio.Lock())
    async with lock:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            parent, stations, _ = parentage.resolve(db, identity, original.get('parent_job'))
            existing=dbs.get(db,'ephemera',ident)
            current=lifecycle.current_job(db,original)
            hereditary_holds = _active_hereditary_holds(db, identity, original.get('parent_job'))
        if (parent['state']!='active' and parent['state']!='paused') or hereditary_holds:
            raise ValueError('identity hold prevents job revival')
        if existing:
            if existing.get('revival_request')!=intent:raise ValueError('revival operation reused with different content')
            if existing.get('admission')=='creating':return await _admit_ephemeral(service,ident)
            return execution_state.job_view(existing,await execution_state.snapshot(service,ident,runtime))
        with contextlib.closing(dbs.reader(service['root'])) as db:
            intents=dbs.execution_controls(db, current['id'])
        latest=max(intents,key=lambda row:row.get('sequence',0),default=None)
        if latest and latest.get('identity')==identity and latest['action'] in ('pause','stop','delete') and latest['state'] in ('pending','applied'):
            raise ValueError('explicit child hold prevents revival; delivery retained')
        observed=await execution_state.snapshot(service,current['id'],runtime)
        if observed['phase'] not in ('complete','failed'):raise RevivalUnavailable('only a completed or failed job can be revived; live/deleted/held work is not replaced')
        folder=service['root']/'ephemera'/origin
        if not (folder/'.knowledge').is_dir() or not (folder/'agent.json').is_file():
            raise RevivalUnavailable('job artifacts were pruned; retained conversation cannot be revived')
        try:
            transcript=await runtime(service,'instances/'+current['id']+'/transcript')
        except ValueError as error:
            if str(error).startswith('HTTP 404'):raise RevivalUnavailable('retained job transcript was pruned') from error
            raise
        if (not isinstance(transcript,dict) or transcript.get('format')!='opencode.projected.v1'
                or not isinstance(transcript.get('data',{}).get('info'),dict)
                or not transcript['data'].get('messages')):
            raise RevivalUnavailable('retained job transcript unavailable; refusing a blank revival')
        retained={'format':transcript['format'],'data':transcript['data']}
        if observed['phase']=='failed':
            await execution_state.control(service,current['id'],'stop','revive:'+operation+':retire',runtime)
        path=folder/'previous'/(current['id']+'.json')
        event_context.atomic(path,json.dumps(transcript,ensure_ascii=False,indent=2)+'\n')
        options=current['options']
        controls={**options.get('policy',{}),**{key:options[key] for key in
            ('priority','instructions','parent_knowledge','notify_parent','agent_tools') if key in options},
            'compaction':current['compaction'],'tools':options['station'].get('tools',['*'])}
        backends=await runtime(service,'backends')
        revive_backend=current['backend']
        if revive_backend not in backends and not current.get('backend_explicit'):
            revive_backend=None
        # Resolve against current parent/station ceilings before reserving the successor.
        spawning.resolve(service['config'],parent,stations,backends,
            backend=revive_backend,station_id=current['station'],configuration=controls)
        with dbs.transaction(service['root']) as db:
            dbs.put(db,'previous_transcripts',current['id'],{'execution':current['id'],'identity':identity,
                'path':str(path),'native':False,'authorized_execution':ident,'job_origin':origin,'kind':'ephemeral',
                'retired_at':time.time(),'successor':ident})
        return await spawn(service,identity,text or 'Revived job is waiting for its parent message.',
            'revive:'+operation,station_id=current['station'],backend=revive_backend,previous=current['id'],
            configuration=controls,include_history=current.get('include_history',False),retained_history=retained,
            start_waiting=text is None,revival_request=intent,parent_job=current.get('parent_job'))


def evaluation_report(service, actor, body):
    if not actor.get('ephemeral'):
        raise ValueError('only the assigned ephemeral evaluator can report this result')
    outcome = body['outcome']
    if outcome not in ('confirmed', 'not_met', 'indeterminate'):
        raise ValueError('invalid evaluation outcome')
    evidence = body.get('evidence', [])
    def _valid_evidence(item):
        if isinstance(item, str):
            return bool(item.strip())
        if isinstance(item, dict):
            return bool(item) and any(
                (isinstance(v, str) and bool(v.strip())) or (not isinstance(v, str) and v is not None)
                for v in item.values()
            )
        return False
    if not isinstance(evidence, list) or (
        outcome == 'confirmed' and (not evidence or not all(_valid_evidence(item) for item in evidence))
    ):
        raise ValueError('a confirmed finding needs evidence references')
    with dbs.transaction(service['root']) as db:
        evaluation = dbs.require(db, 'evaluations', actor['execution'])
        if evaluation['outcome'] != 'pending':
            if evaluation.get('report') != body:
                raise ValueError('evaluation already has a different result')
            return evaluation
        evaluation.update(outcome=outcome, report=body, reported_at=time.time())
        if outcome == 'confirmed':
            event = publish_tx(db, evaluation['stream'], evaluation['type'], {
                'condition': evaluation['condition'], 'candidate': evaluation['candidate'],
                'evaluator': actor['execution'], 'evidence': evidence, 'finding': body.get('finding', '')},
                actor['execution'], 'evaluation:' + actor['execution'], evaluation['candidate'])
            evaluation['event'] = event['id']
        dbs.put(db, 'evaluations', actor['execution'], evaluation)
        db.execute('UPDATE deliveries SET status=? WHERE id=?', (outcome, evaluation['delivery']))
        job=dbs.require(db,'ephemera',actor['execution'])
        if job.get('completion')=='explicit':
            execution_state.stage_control(db,service,actor['execution'],'complete','evaluation:'+actor['execution'],result=dbs.canonical(body))
        return evaluation


def _grant_spawn_stations(service, db, identity, station_ids):
    """Grant one or more existing stations to an identity's spawn_stations and sync agent.json."""
    if isinstance(station_ids, str):
        station_ids = [station_ids]
    if not isinstance(station_ids, list) or not station_ids or any(not isinstance(s, str) or not s.strip() for s in station_ids):
        raise ValueError('station must be a nonempty station ID or list of station IDs')
    for sid in station_ids:
        dbs.require(db, 'stations', named(sid))
    defn = identity.setdefault('definition', {})
    existing = list(defn.get('spawn_stations') or [])
    for sid in station_ids:
        if sid not in existing:
            existing.append(sid)
    defn['spawn_stations'] = existing
    dbs.put(db, 'identities', identity['id'], identity)
    folder = event_context.identity_directory(service['root'], identity)
    config_path = folder / 'agent.json'
    if config_path.is_file():
        try:
            cfg = json.loads(config_path.read_text())
            if isinstance(cfg, dict):
                cfg['spawn_stations'] = list(existing)
                event_context.atomic(config_path, json.dumps(cfg, indent=2) + '\n')
        except (OSError, ValueError):
            pass
    return list(existing)


def _create_agent_station(service, actor, identity, body):
    """Allow a persistent identity to create a sub-station within its already-granted directories."""
    if actor['ephemeral']:
        raise ValueError('create_station requires a persistent identity')
    sid = named(body['id'])
    raw_dir = body.get('directory')
    if not isinstance(raw_dir, str) or not raw_dir.strip() or '\x00' in raw_dir:
        raise ValueError('station directory must be a nonempty path string')
    try:
        target_dir = Path(raw_dir.strip()).expanduser().resolve(strict=True)
    except OSError as error:
        raise ValueError('station directory does not exist') from error
    if not target_dir.is_dir():
        raise ValueError('station directory must exist')
    with dbs.transaction(service['root']) as db:
        ident = dbs.require(db, 'identities', identity['id'])
        granted_ids = list(dict.fromkeys([ident['station'], *(ident.get('definition') or {}).get('spawn_stations', [])]))
        base_station = None
        base_dir = None
        for gid in granted_ids:
            st = dbs.get(db, 'stations', gid)
            if not st or st.get('sandbox') or not st.get('directory'):
                continue
            try:
                st_dir = Path(st['directory']).expanduser().resolve(strict=True)
            except OSError:
                continue
            if target_dir == st_dir or target_dir.is_relative_to(st_dir):
                if base_dir is None or len(st_dir.parts) > len(base_dir.parts):
                    base_station = st
                    base_dir = st_dir
        if base_station is None or base_dir is None:
            raise ValueError('station directory must be within an already-granted non-sandbox station')
        forbidden = list(base_station.get('forbidden_roots') or [])
        for froot in forbidden:
            try:
                fpath = Path(froot).expanduser().resolve()
            except OSError:
                continue
            if target_dir.is_relative_to(fpath):
                raise ValueError('station directory overlaps forbidden root')
        base_tools = list(base_station.get('tools', ['*']))
        tools = body.get('tools', base_tools)
        if not isinstance(tools, list) or any(not isinstance(t, str) for t in tools):
            raise ValueError('tools must be a list of tool names')
        if '*' not in base_tools and not set(tools) <= set(base_tools):
            raise ValueError('station tools exceed base station grants')
        record = {
            'id': sid,
            'directory': str(target_dir),
            'tools': list(tools),
            **({'forbidden_roots': forbidden} if forbidden else {}),
        }
        if 'agent_tools' in body and body['agent_tools'] is not None:
            base_agent_tools = list(base_station.get('agent_tools', ['*']))
            atools = body['agent_tools']
            if not isinstance(atools, list) or any(not isinstance(t, str) for t in atools):
                raise ValueError('agent_tools must be a list')
            if '*' not in base_agent_tools and ('*' in atools or not set(atools) <= set(base_agent_tools)):
                raise ValueError('station agent_tools exceed base station grants')
            record['agent_tools'] = list(atools)
        elif 'agent_tools' in base_station:
            record['agent_tools'] = list(base_station['agent_tools'])
        if 'knowledge' in body and body['knowledge'] is not None:
            if not isinstance(body['knowledge'], bool):
                raise ValueError('knowledge must be a boolean')
            record['knowledge'] = body['knowledge']
        if 'knowledge_project' in body and body['knowledge_project'] is not None:
            raw_kp = body['knowledge_project']
            if not isinstance(raw_kp, str) or not raw_kp.strip() or '\x00' in raw_kp:
                raise ValueError('knowledge_project must be a nonempty path string')
            kp_in = Path(raw_kp.strip()).expanduser()
            if not kp_in.is_absolute():
                kp_in = target_dir / kp_in
            try:
                kp_dir = kp_in.resolve(strict=True)
            except OSError as error:
                raise ValueError('configured knowledge_project does not exist') from error
            if kp_dir.name == '.knowledge' and kp_dir.is_dir():
                kp_dir = kp_dir.parent
            if not (kp_dir == base_dir or kp_dir.is_relative_to(base_dir)):
                raise ValueError('knowledge_project must be within base station directory')
            if not (kp_dir / '.knowledge').is_dir():
                raise ValueError('configured knowledge_project has no knowledge tree')
            for froot in forbidden:
                try:
                    fpath = Path(froot).expanduser().resolve()
                except OSError:
                    continue
                if kp_dir.is_relative_to(fpath):
                    raise ValueError('knowledge_project overlaps forbidden root')
            record['knowledge_project'] = str(kp_dir)
        validate_station_fields(record, require_directory=True)
        if service.get('config', {}).get('protected_roots'):
            grants.validate_station_config(record, [ident['id']], service['config'])
        existing = dbs.get(db, 'stations', sid)
        if existing is not None and existing != record:
            raise ValueError('existing station has different settings')
        dbs.put(db, 'stations', sid, record)
        spawn_stations = _grant_spawn_stations(service, db, ident, [sid])
    return {**record, 'spawn_stations': spawn_stations}


def event_subscriptions(service, actor, body, *, remove=False):
    streams=body.get('streams',[])
    if not isinstance(streams,list) or any(not isinstance(item,str) or not item for item in streams):
        raise ValueError('streams must be a list of existing stream names')
    event_type=body.get('type')
    filters=body.get('equals',{})
    if event_type is not None and not isinstance(event_type,str):raise ValueError('type must be text')
    if not isinstance(filters,dict):raise ValueError('equals must be a mapping')
    options={key:body[key] for key in ('condition','when','result_stream','result_type','emit_payload','evaluator_backend','evaluator_station','delivery_mode','require_ack') if key in body}
    if 'delivery_mode' in options:event_context.validate_delivery_mode(options['delivery_mode'])
    if 'require_ack' in options and not isinstance(options['require_ack'], bool):raise ValueError('require_ack must be a boolean')
    if 'emit_payload' in options:
        if not isinstance(options['emit_payload'], dict):
            raise ValueError('emit_payload must be an object')
        if not options.get('result_stream') or options.get('condition'):
            raise ValueError('emit_payload requires a deterministic result_stream without condition')
    if 'condition' in options:
        if not isinstance(options['condition'],str) or not options['condition'].strip():raise ValueError('condition must be nonempty text')
        if not isinstance(options.get('result_stream'),str):raise ValueError('condition needs a result_stream')
        if any(not isinstance(value,str) or not value for key,value in options.items() if key not in ('when','require_ack','emit_payload')):raise ValueError('subscription options must be nonempty text')
    else:
        if options.keys() & {'evaluator_backend', 'evaluator_station'}:
            raise ValueError('evaluator options require a condition')
        if 'result_type' in options and not options.get('result_stream'):
            raise ValueError('result_type requires result_stream')
        if 'result_stream' in options:
            if not isinstance(options['result_stream'], str) or not options['result_stream']:
                raise ValueError('result_stream must be nonempty text')
            if 'result_type' in options and (not isinstance(options['result_type'], str) or not options['result_type']):
                raise ValueError('result_type must be nonempty text')
    deterministic_emit = bool(options.get('result_stream') and not options.get('condition'))
    semantic={key:value for key,value in options.items() if key in ('condition','when','result_stream','result_type','emit_payload')}
    with dbs.transaction(service['root']) as db:
        identity=dbs.get(db,'identities',actor['identity'])
        if identity is None and actor['identity']=='__interactive__' and actor.get('ephemeral'):
            job=dbs.require(db,'ephemera',actor['execution'])
            if job['parent']!='__interactive__':raise ValueError('job belongs to another identity')
            identity={'id':'__interactive__','publish':['*'],'definition':{}}
        if identity is None:raise ValueError('identity does not exist')
        if 'when' in options:
            from . import event_resources, system_metrics
            station_id = None
            if actor.get('ephemeral'):
                ep = dbs.get(db, 'ephemera', actor['execution'])
                station_id = (ep or {}).get('station')
            if not station_id:
                station_id = identity.get('station')
            binding = dbs.get(db, 'stations', station_id) if station_id else {}
            r_roots = event_resources.read_roots(binding or {})
            f_roots = event_resources.forbidden_roots(binding or {})
            options['when'] = system_metrics.validate_when(options['when'], read_roots=r_roots, forbidden_roots=f_roots)
            if r_roots is not None:
                options['read_roots'] = r_roots
            if f_roots:
                options['forbidden_roots'] = f_roots
            semantic['when'] = options['when']
        ceiling=identity['definition'].get('subscribe',identity['publish'])
        if options.get('result_stream'):
            result_stream=dbs.require(db,'streams',options['result_stream'])
            if '*' not in identity['publish'] and result_stream['id'] not in identity['publish']:raise ValueError('result stream publication is not granted')
        location=disclosure.execution_location(db,identity,actor['execution'] if actor['ephemeral'] else None)
        existing=dbs.objects(db,'subscriptions')
        owned=lambda row: row.get('target')==identity['id'] and (row.get('execution')==actor['execution'] if actor['ephemeral'] else not row.get('execution'))
        if remove:
            removed=[]
            for row in existing:
                if not owned(row) or row['stream'] not in streams:continue
                if actor['ephemeral'] and row['stream']=='agent.messages' and row['id'].startswith('messages.'):continue
                if event_type is not None and row.get('type')!=event_type:continue
                if filters and row.get('equals')!=filters:continue
                row['enabled']=False;dbs.put(db,'subscriptions',row['id'],row)
                db.execute("UPDATE deliveries SET status='cancelled',error='subscription disabled' WHERE subscription=? AND status='pending'",(row['id'],))
                removed.append(row)
            return removed
        if not streams:return [row for row in existing if owned(row) and row.get('enabled',True)]
        prepared=[]
        for stream in dict.fromkeys(streams):
            definition=dbs.require(db,'streams',stream)
            owned_lifecycle=False
            if stream.startswith('agent.lifecycle.'):
                origin=stream[len('agent.lifecycle.'):];job=dbs.get(db,'ephemera',origin)
                if not job or not parentage.owns(actor,job,db):raise ValueError('lifecycle stream belongs to another identity')
                owned_lifecycle=True
            inherited=any(row.get('target')==identity['id'] and row['stream']==stream and row.get('enabled',True) for row in existing)
            if '*' not in ceiling and stream not in ceiling and not inherited and not owned_lifecycle and definition.get('owner') != identity['id'] and not (definition.get('system') and definition.get('public_metadata')):raise ValueError('stream subscription is not granted')
            caller_provider = disclosure.execution_provider(db, identity, actor['execution'] if actor['ephemeral'] else None)
            def_ap = spawning.effective_allowed_providers(definition)
            if not spawning.provider_permitted(location, caller_provider, def_ap):
                grants.validate_message(True, location)
            if options.get('result_stream') and def_ap is not None:
                res_ap = spawning.effective_allowed_providers(result_stream)
                if res_ap is None or not (res_ap <= def_ap):
                    raise ValueError('restricted semantic subscription requires a matching restricted result_stream')
            forced={}
            if stream.startswith('mailbox.'):raise ValueError('mailbox streams are not agent inboxes')
            if stream=='agent.messages':forced={'payload.to':actor['execution'] if actor['ephemeral'] else identity['id']}
            if stream=='agent.jobs':
                parent_job=dbs.require(db,'ephemera',actor['execution']) if actor['ephemeral'] else None
                forced={'payload.parent':parent_job.get('origin',parent_job['id']) if parent_job else identity['id']}
            if stream=='agent.lifecycle':forced={'payload.identity':identity['id']}
            if stream=='user.messages':forced={'publisher':actor['execution'] if actor['ephemeral'] else identity['id']}
            if any(key in filters and filters[key]!=value for key,value in forced.items()):raise ValueError('event filter exceeds addressed stream grant')
            equals={**filters,**forced}
            ack_option={'require_ack':True} if options.get('require_ack') else {}
            # A plain subscription to one's persistent inbox names the built-in
            # message.sent route. Prefer it even over a disabled wildcard alias.
            if (not actor['ephemeral'] and stream=='agent.messages' and event_type in (None,'message.sent')
                    and equals==forced and not semantic):
                inbox=next((row for row in existing if row['id']=='messages.'+identity['id']),None)
                if (inbox and owned(inbox) and inbox['stream']==stream and inbox.get('type')=='message.sent'
                        and inbox.get('equals')==equals and not inbox.get('condition') and not inbox.get('action')
                        and bool(inbox.get('require_ack'))==bool(options.get('require_ack'))):
                    inbox.update(enabled=True,**options);prepared.append(inbox);continue
            equivalent=next((row for row in existing if owned(row) and row['stream']==stream and row.get('type')==event_type
                and row.get('equals',{})==equals and {key:row[key] for key in ('condition','when','result_stream','result_type','emit_payload') if key in row}==semantic
                and bool(row.get('require_ack'))==bool(options.get('require_ack'))
                and row.get('action')==('emit' if deterministic_emit else None)),None)
            if equivalent:
                equivalent.update(enabled=True,**options);prepared.append(equivalent);continue
            if event_type is None and not filters and not semantic and not deterministic_emit:
                existing_stream=next((row for row in existing if owned(row) and row['stream']==stream
                    and row.get('enabled',True) and not row.get('condition') and not row.get('action') and not row.get('when')
                    and not row.get('sink')
                    and ('require_ack' not in options or bool(row.get('require_ack'))==bool(options.get('require_ack')))),None)
                if existing_stream:
                    existing_stream.update(enabled=True,**options);prepared.append(existing_stream);continue
            mandatory=next((row for row in existing if row['id']=='messages.'+actor['execution']),None)
            if actor['ephemeral'] and stream=='agent.messages' and not semantic and event_type in (None,'message.sent') and equals==forced and mandatory:
                mandatory.update(options);prepared.append(mandatory);continue
            key='events.'+dbs.digest([actor['execution'],stream,event_type,equals,*([semantic] if semantic else []),*([ack_option] if ack_option else [])])
            row={'id':key,'stream':stream,'target':identity['id'],'enabled':True,'equals':equals,**options}
            if deterministic_emit:row['action']='emit'
            if actor['ephemeral']:row['execution']=actor['execution']
            if event_type is not None:row['type']=event_type
            conflict = _find_conflicting_model_facing_subscription(db, row)
            if conflict is not None:
                raise ValueError(
                    f"already subscribed to stream {stream} ({conflict['id']}); unsubscribe first before changing subscription"
                )
            prepared.append(row)
        for row in prepared:
            if not remove:row.pop('system_default',None)
            dbs.put(db,'subscriptions',row['id'],row)
        return prepared


def ensure_system_subscriptions(db, subject=None, *, ephemeral=False):
    if subject is None:
        for row in dbs.objects(db,'subscriptions'):
            if row.get('system_default') and row['stream']=='system.tools' and row.get('enabled',True):
                row['enabled']=False
                dbs.put(db,'subscriptions',row['id'],row)
                db.execute("UPDATE deliveries SET status='cancelled',error='catalog refresh does not wake agents' WHERE subscription=? AND status='pending'",(row['id'],))
        for identity in dbs.objects(db,'identities'):ensure_system_subscriptions(db,identity)
        for job in dbs.objects(db,'ephemera'):ensure_system_subscriptions(db,job,ephemeral=True)
        return
    if subject.get('state')=='deleted':return
    owner=subject['parent'] if ephemeral else subject['id']
    origin=job_lifecycle.job_origin(subject) if ephemeral else subject['id']
    for stream in dbs.objects(db,'streams'):
        if stream['id']=='system.tools':continue  # MCP refreshes catalogs without model work.
        if not stream.get('system') or not stream.get('public_metadata'):continue
        key='system.'+dbs.digest([stream['id'],'job' if ephemeral else 'identity',origin])
        if dbs.get(db,'subscriptions',key) is not None:continue  # disabled records are opt-out tombstones
        row={'id':key,'stream':stream['id'],'target':owner,'system_default':True}
        if ephemeral:row['execution']=lifecycle.current_job(db,subject)['id']
        dbs.put(db,'subscriptions',key,row)


def _compact_output(value, limit=8192):
    if value is None:
        return None
    raw = dbs.canonical(value)
    if len(raw) <= limit:
        return value
    if isinstance(value, dict):
        text = value.get('text') if isinstance(value.get('text'), str) else None
        if text is None and isinstance(value.get('output'), dict) and isinstance(value['output'].get('text'), str):
            text = value['output']['text']
        if text is not None:
            return {'type': value.get('type', 'session.result'), 'text': text[:limit], 'truncated': True}
        return {'type': value.get('type', 'session.result'), 'summary': raw[:limit], 'truncated': True}
    if isinstance(value, str):
        return value[:limit]
    return raw[:limit]


def tool_catalog_revision(service, *, force=False):
    now_mono = time.monotonic()
    cached = service.get('_tool_catalog_cache')
    if not force and cached and (now_mono - cached[0]) < 30.0:
        return cached[1]
    from .mcp import TOOLS
    providers={}
    for key,value in service['config'].get('tool_providers',{}).items():
        try:
            providers[key]=importlib.import_module(value['module']).catalog(value)
        except Exception as error:
            providers[key]={'error':type(error).__name__}
    file_grant_fields=('directory','filesystem_roots','read_paths','write_paths','knowledge_read','knowledge_write','forbidden_roots')
    with dbs.transaction(service['root']) as db:
        stations={row['id']:row for row in dbs.objects(db,'stations')}
        identities={row['id']:row for row in dbs.objects(db,'identities')}
        scope_grants={}
        for identity in identities.values():
            definition=identity['definition'];station=stations.get(identity['station'],{})
            station_grants={f:station.get(f) for f in file_grant_fields if f in station}
            scope_grants['identity:'+identity['id']]=dbs.digest([definition.get('agent_tools',station.get('agent_tools',['*'])),definition.get('tool_providers',[]),station_grants])
        for row in db.execute(
            "SELECT id, json_extract(body, '$.parent') AS parent, json_extract(body, '$.station') AS station, "
            "json_extract(body, '$.options.agent_tools') AS agent_tools "
            "FROM objects WHERE kind='ephemera' "
            "AND COALESCE(json_extract(body, '$.state'), '') NOT IN ('complete','failed','deleted','cancelled','stopped')"
        ):
            parent=identities.get(row['parent'],{})
            definition=parent.get('definition',{});station=stations.get(row['station'],{})
            station_grants={f:station.get(f) for f in file_grant_fields if f in station}
            at_raw=row['agent_tools']
            at=json.loads(at_raw) if isinstance(at_raw,str) else definition.get('agent_tools',station.get('agent_tools',['*']))
            scope_grants['job:'+row['id']]=dbs.digest([at,definition.get('tool_providers',[]),station_grants])
        old=dbs.get(db,'service_status','tool_catalog')
        previous=(old or {}).get('grants',{})
        revision=(old or {}).get('grant_revision',0)+int(any(key in previous and previous[key]!=value for key,value in scope_grants.items()))
        version=dbs.digest({'core':TOOLS,'providers':providers,'grant_revision':revision})
        if not old or old['version']!=version:
            dbs.put_generated_stream(db, {'id':'system.tools','system':True,'public_metadata':True})
            ensure_system_subscriptions(db)
            event=publish_tx(db,'system.tools','tools.changed',{'version':version},'system',None)
            old={'version':version,'seq':event['seq']}
        old.update(grants=scope_grants,grant_revision=revision)
        dbs.put(db,'service_status','tool_catalog',old)
    if service.get('wake') is not None:service['wake'].set()
    result = {'version':old['version'],'seq':old['seq']}
    service['_tool_catalog_cache'] = (time.monotonic(), result)
    return result


def _alert_prefill_hell(service, record):
    """Wake cointos-maintainer immediately when sustained local prefill hell is detected."""
    target = service.get('config', {}).get('prefill_fault_target', 'cointos-maintainer')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        if dbs.get(db, 'identities', target) is None:
            return None
    data = record.get('data') or {}
    seq = record.get('seq') or int(time.time())
    active_ids = data.get('active_ids') or []
    benched_ids = data.get('benched_ids') or []
    detail = data.get('detail') or {}
    return publish(service, {
        'stream': 'agent.messages',
        'type': 'message.sent',
        'payload': {
            'to': target,
            'kind': 'local_agent.prefill_hell',
            'scheduler_seq': seq,
            'active_ids': active_ids,
            'benched_ids': benched_ids,
            'detail': detail,
            'text': (
                f'PREFILL HELL ALARM LATCHED (10-min 90%-response EMA, tau={detail.get("tau_seconds")}s): '
                f'prefill_ratio={detail.get("prefill_ratio")} (decode:prefill={detail.get("decode_to_prefill")}, '
                f'work={detail.get("work_s")}s, prefill={detail.get("prefill_s")}s, decode={detail.get("decode_s")}s), '
                f'active={active_ids}, benched={benched_ids}. '
                f'Investigate Halogen KV pressure and local admission, verify recovery, then reset the latch via '
                f'POST /local-agents/prefill-alarm/reset on the scheduler.'
            ),
        },
        'id': f'prefill-hell:{seq}',
    }, 'system')


def _alert_alarm_failure(service, seq, sender, title, reason):
    """Wake cointos-maintainer immediately when an emergency phone alarm fails to fire."""
    target = service.get('config', {}).get('alarm_fault_target', 'cointos-maintainer')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        if dbs.get(db, 'identities', target) is None:
            return None
    return publish(service, {
        'stream': 'agent.messages',
        'type': 'message.sent',
        'payload': {
            'to': target,
            'kind': 'emergency_alarm.failed',
            'alarm_seq': seq,
            'sender': sender,
            'title': title,
            'text': (
                f'URGENT ALARM DELIVERY FAULT: Emergency alarm seq={seq} (from {sender}, title="{title}") '
                f'failed to confirm firing on David\'s phone: {reason}. Investigate immediately.'
            ),
        },
        'id': f'alarm-fault:{seq}',
    }, 'system')


async def _watch_alarm_confirmation(service, seq, sender, title, timeout):
    try:
        await asyncio.sleep(timeout)
    except asyncio.CancelledError:
        return
    if service.get('closing'):
        return
    key = f'alarm:{seq}'
    with contextlib.closing(dbs.reader(service['root'])) as db:
        rec = dbs.get(db, 'emergency_alarms', key)
    if rec and rec.get('status') in ('fired', 'failed'):
        return
    _alert_alarm_failure(service, seq, sender, title, f'no phone confirmation within {int(timeout)}s')


async def _desktop_speech(service, body):
    """Resolve the recorder's pinned binding before publishing anything."""
    stream = body['stream']
    with contextlib.closing(dbs.reader(service['root'])) as db:
        # A lost acknowledgement may straddle the upgrade from raw words.
        prior = db.execute('SELECT * FROM events WHERE operation=?', (body['id'],)).fetchone()
        if prior:
            event = dbs.event(prior)
            if (event['stream'] != stream or event['publisher'] != 'system'
                    or event['type'] != 'words' or event['payload'] != body['payload']):
                raise PublicationConflict('publication ID reused with different content')
            return event
        sub = dbs.require(db, 'subscriptions', stream)
        if sub['stream'] != stream or not sub.get('enabled', True):
            raise ValueError('Invalid desktop voice binding')
        # Job replacement updates execution without renaming the pinned stream.
        recipient = sub.get('execution') or sub['target']
    return await _hub_send(service, chat.ADDRESS, {
        'id': body['id'], 'to': recipient, 'text': body['payload']['text'],
        'dictated': True, 'recording': body['payload']['recording'],
    })


async def _hub_send(service, sender, body, binding=None, sender_name=None):
    body = dict(body)
    body.setdefault('text', '')
    body.setdefault('id', secrets.token_hex(16))
    event = await asyncio.to_thread(chat_media.send, service, sender, body, binding, sender_name,
                                    publish_tx, _replayed_message)
    if service.get('wake') is not None:
        service['wake'].set()
    _notify_event(service, event)
    return event


async def tool(service, actor, name, body):
    from . import tool_results
    if name in ('read_transcript', 'read_previous_transcript'):
        from . import transcript_cli
        transcript_cli.require_agent_selection(body)
    if actor.get('ephemeral') and name not in ('catalog','provider_tools','version'):
        from . import expiry
        await asyncio.to_thread(expiry.touch, service['root'], actor['execution'])
    value = await _tool(service, actor, name, body)
    if name in ('catalog', 'provider_tools', 'version'):
        return value
    value = tool_results.directory_view(name, value, body)
    return tool_results.present(service, actor, name, value, include_result=name == 'ephemeral_status' and body.get('include_result') is True)


async def _manage_event_resource(service, actor, identity, binding, name, body):
    from . import event_resources
    result = await asyncio.to_thread(event_resources.manage, service, actor, identity, binding, name, body)
    if service.get('wake'):
        service['wake'].set()
    _notify_sources(service)
    return result


async def _spawn_backend_catalog(service, body, parent, stations, *, usage_only=False):
    fields = {'station', 'provider'} if usage_only else {'station', 'compaction', 'budget', 'provider', 'detail'}
    unknown = sorted(set(body) - fields)
    if unknown:
        print(f'cointos.service: ignoring unknown backend lookup argument(s) {unknown}', file=sys.stderr)
    station_id = None
    raw_station = body.get('station')
    if isinstance(raw_station, str) and raw_station:
        station_id = raw_station
    elif raw_station is not None:
        print(f'cointos.service: ignoring unusable station={raw_station!r}; using default None', file=sys.stderr)
    provider = None
    raw_provider = body.get('provider')
    if isinstance(raw_provider, str) and raw_provider:
        provider = raw_provider
    elif raw_provider is not None:
        print(f'cointos.service: ignoring unusable provider={raw_provider!r}; using default None', file=sys.stderr)
    compaction = True
    if 'compaction' in body and body['compaction'] is not None:
        if type(body['compaction']) is bool:
            compaction = body['compaction']
        else:
            print(f"cointos.service: ignoring unusable compaction={body['compaction']!r}; using default True", file=sys.stderr)
    budget = False
    if 'budget' in body and body['budget'] is not None:
        if type(body['budget']) is bool:
            budget = body['budget']
        else:
            print(f"cointos.service: ignoring unusable budget={body['budget']!r}; using default False", file=sys.stderr)
    local_id = service.get('config', {}).get('spawn_local_backend')
    action = 'backends?' + urlencode({'observe_local': local_id}) if local_id and provider in (None, 'local') else 'backends'
    backends = await runtime(service, action)
    resources = None
    local_candidates = [
        info for info in spawning.agent_backends(service.get('config', {}), backends).values()
        if info.get('location') == 'local'
    ]
    if len(local_candidates) > 1:
        try:
            resources = from_telemetry(await runtime(service, 'telemetry'))
        except Exception as error:
            print(f'cointos.service: local backend resource telemetry unavailable: {error}', file=sys.stderr)
    rows = spawning.backend_catalog(
        service.get('config', {}), parent, stations, backends, station_id=station_id,
        compaction=compaction, resources=resources,
    )
    if provider is not None:
        rows = [row for row in rows if row['provider'] == provider]
    if not usage_only and not budget:
        return rows
    try:
        providers = await asyncio.wait_for(
            runtime(service, 'backends/budget', {'backend_ids': [row['id'] for row in rows],
                                                 **({'include_prices': False} if usage_only else {})}),
            timeout=12,
        )
    except (OSError, ValueError):
        providers = {}
    station_id = station_id or parent['station']
    for provider_id in {row['provider'] for row in rows if row.get('location') == 'hosted'}:
        entry = providers.setdefault(provider_id, {'allowances': [], 'models': {}})
        known = {name for item in entry['allowances'] for name in item.get('backend_ids', [])}
        missing = [row['id'] for row in rows if row['provider'] == provider_id and row['id'] not in known]
        if missing:
            entry['allowances'].append({'backend_ids': missing, 'status': 'unknown', 'reason': 'budget_lookup_unavailable'})
    from . import backend_usage
    usage, by_backend = backend_usage.summarize(rows, providers)
    result = {'usage': usage, 'station': station_id}
    if usage_only:
        return result
    if not body.get('detail'):
        prices = {key: entry['models'] for key, entry in providers.items() if entry.get('models')}
        return {**result, 'backends': rows, 'prices': prices}
    for row in rows:
        row['usage'] = by_backend[row['id']]
    return {**result, 'backends': rows, 'providers': providers}


def read_archived_event(service, folder, body):
    ref = body['id']
    if type(ref) is int:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            row = db.execute('SELECT id FROM events WHERE seq=?', (str(ref),)).fetchone()
        if not row:
            raise ValueError("event is not in this agent's delegated event archive")
        ref = row['id']
    ident = named(ref)
    path = folder / 'events' / (ident + '.json')
    if not path.is_file():
        raise ValueError("event is not in this agent's delegated event archive")
    return json.loads(path.read_text())


async def _request_refresh(service, actor, body, job):
    target = context_control.job_target(job) if job else actor['identity']
    lock = service.setdefault('context_rollover_locks', {}).setdefault(target, asyncio.Lock())
    async with lock:
        return context_control.request(service, actor['identity'], actor['execution'], body.get('handoff'), body.get('id'))


async def _complete_job(service, actor, body):
    result=body.get('result')
    if not isinstance(result,str):raise ValueError('complete_job requires an explicit result string')
    operation='complete:'+actor['execution']+':'+str(body.get('id') or 'job')
    status=await execution_state.control(service,actor['execution'],'complete',operation,runtime,result=result)
    return {'id': actor['execution'], 'state': status['phase']}


async def _reply_tool(service, actor, body, sender):
    """Reply to received user or agent messages and mark user messages handled."""
    message_ids = reply_tracking.normalize_message_ids(body.get('message_ids'))
    with contextlib.closing(dbs.reader(service['root'])) as db:
        reply_tracking.validate_event_ids(db, sender, message_ids)
    text = body.get('text')
    if text is not None and not isinstance(text, str):
        raise ValueError('reply text must be a string')
    attachments = body.get('attachments')
    if attachments is not None and not isinstance(attachments, list):
        raise ValueError('attachments must be a list')
    has_attachments = bool(attachments)
    sent_event = None
    if (text is not None and text != '') or has_attachments:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            resolved_eids = reply_tracking.resolve_event_ids(db, sender, message_ids)
            # An addressed event identifies its conversation. Never turn a
            # worker reply into a user broadcast or bypass send_message grants.
            routes = {}
            for eid in resolved_eids:
                row = db.execute("""SELECT publisher FROM events WHERE id=? AND stream='agent.messages'
                    AND type='message.sent' AND json_extract(payload,'$.to')=?""", (eid, sender)).fetchone()
                if row:
                    routes[eid] = row['publisher']
        if routes:
            if len(set(routes.values())) != 1 or routes.keys() != set(message_ids):
                raise ValueError('reply to each conversation separately')
            reply_to, recipient = next(iter(routes.items()))
            sent = await _tool(service, actor, 'send_message', {
                **({'id': body['id']} if body.get('id') else {}),
                'to': recipient, 'text': text or '', 'reply_to': reply_to, '_skip_reply_mark': True,
                **({'attachments': attachments} if has_attachments else {}),
            })
            with dbs.transaction(service['root']) as db:
                marked = reply_tracking.mark_handled(
                    db, sender, message_ids, reply_event_id=sent['id'],
                )
            return {**sent, 'ok': True, 'sent': sent['id'], 'handled': marked['handled'], 'already_handled': marked['already_handled']}
        if has_attachments:
            raise ValueError('Attachments require mailbox:dashboard-chat')
        reply_to = resolved_eids[0] if resolved_eids else None
        sent_event = publish(service, {
            'stream': 'user.messages', 'type': 'message.sent',
            'payload': {'to': 'user', 'text': text, 'reply_to': reply_to},
            'id': body.get('id'), 'causation': reply_to,
        }, sender)
    with dbs.transaction(service['root']) as db:
        marked = reply_tracking.mark_handled(
            db, sender, message_ids,
            reply_event_id=sent_event['id'] if sent_event else None,
        )
    return {
        'ok': True,
        'accepted': True,
        'handled': marked['handled'],
        'already_handled': marked['already_handled'],
        'sent': sent_event['id'] if sent_event else None,
        **({'id': sent_event['id'], 'seq': sent_event['seq'], 'to': 'user', 'delivery': 'queued'} if sent_event else {}),
    }


async def _tool(service, actor, name, body):
    catalog_request=name in ('catalog','provider_tools','version')
    if actor.get('external'):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            ephemeral = dbs.require(db, 'ephemera', actor['execution'])
        if not catalog_request and ephemeral.get('state') not in ('active', 'running', 'idle', 'queued', 'waiting'):
            raise ValueError('external session is inactive')
        identity = {
            'id': '__interactive__', 'state': 'active', 'station': None,
            'publish': ['*'],
            'backend_location': actor.get('locality', 'hosted'),
            'definition': {'tool_providers': []},
        }
        sender = actor['execution']
        binding = {'directory': actor.get('directory', str(Path.home()))}
        if service.get('config', {}).get('protected_roots'):
            denied = grants.forbidden_roots(['__interactive__'], service.get('config', {}))
            if denied:
                binding['forbidden_roots'] = denied
        if name == 'version':
            return tool_catalog_revision(service)
        if name == 'catalog':
            from . import mcp as mcp_module
            allowed = {
                'session_info', 'list_identities', 'list_backends', 'get_provider_usage', 'list_metrics', 'list_streams',
                'create_stream', 'configure_source', 'remove_source', 'list_sources',
                'send_message', 'reply', 'inbox', 'emit_event', 'ack_event', 'read_event',
                'subscribe_events', 'unsubscribe_events', 'list_subscriptions',
                'spawn_ephemeral', 'list_ephemera', 'ephemeral_status', 'control_ephemeral', 'read_transcript',
            }
            if ephemeral.get('standalone') and context_control.local_job(ephemeral):
                allowed.update(('refresh_context', 'complete_job'))
            return [item for item in mcp_module.TOOLS if item['name'] in allowed]
        if ephemeral.get('standalone') and context_control.local_job(ephemeral):
            if name == 'refresh_context':
                return await _request_refresh(service, actor, body, ephemeral)
            if name == 'complete_job':
                return await _complete_job(service, actor, body)
        if name in ('create_stream','configure_source','list_sources','remove_source'):
            return await _manage_event_resource(service, actor, identity, binding, name, body)
        if name == 'read_event':
            return read_archived_event(service, service['root'] / 'ephemera' / sender, body)
        if name == 'session_info':
            from .external_sessions import resource_guidance
            return {
                'id': ephemeral['id'], 'temporary': True, 'driver': 'external',
                'event_resources': resource_guidance(),
                'knowledge_tree': ephemeral.get('knowledge_tree'),
                'directory': ephemeral.get('directory'),
                'locality': ephemeral.get('backend_location', 'hosted'),
                'provider': ephemeral.get('provider'),
                'state': ephemeral.get('state'),
            }
        if name == 'list_identities':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                stations_map = {s['id']: s for s in dbs.objects(db, 'stations')}
                idents = [
                    {'id': item['id'], 'kind': 'persistent', 'state': item.get('state'), 'station': item.get('station')}
                    for item in dbs.objects(db, 'identities')
                    if item.get('state') != 'deleted' and not (stations_map.get(item.get('station')) or {}).get('sandbox')
                ]
                from . import external_sessions
                exts = [
                    {'id': item['id'], 'name': item.get('name'), 'slug': item.get('slug'), 'kind': 'ephemeral', 'driver': item.get('driver', 'managed'), 'state': item.get('state'),
                     'title': item.get('title'), 'directory': item.get('directory'), 'created_at': item.get('created_at'),
                     'provider': item.get('provider'), 'locality': item.get('backend_location'),
                     'online': external_sessions.is_alive(item) if item.get('driver') == 'external' else True}
                    for item in dbs.objects(db, 'ephemera')
                    if item.get('state') in ('active', 'running', 'idle', 'queued', 'waiting')
                    and (item.get('driver') != 'external' or external_sessions.is_alive(item) or item.get('id', '').startswith('opencode_ses_'))
                    and not (stations_map.get(item.get('station')) or {}).get('sandbox')
                ]
            return {'identities': idents, 'ephemera': exts}
        if name in ('list_backends', 'get_provider_usage'):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                parent, stations, _ = parentage.resolve(db, '__interactive__', sender)
            stations.setdefault(parent['station'], binding)
            return await _spawn_backend_catalog(service, body, parent, stations, usage_only=name == 'get_provider_usage')
        if name == 'list_metrics':
            from . import system_metrics
            return await asyncio.to_thread(
                system_metrics.catalog,
                include_values=bool(body.get('include_values', True)),
                group=body.get('group'),
                service=service,
            )
        if name == 'list_streams':
            loc = actor.get('locality', 'hosted')
            prov = actor.get('provider')
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return [s for s in dbs.objects(db, 'streams')
                        if spawning.provider_permitted(loc, prov, spawning.effective_allowed_providers(s))]
        if name == 'list_subscriptions':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return [
                    {key: row[key] for key in ('id', 'stream', 'type', 'equals', 'enabled', 'delivery_mode', 'require_ack', 'action') if key in row}
                    for row in dbs.objects(db, 'subscriptions')
                    if row.get('target') == '__interactive__' and row.get('execution') == sender
                ]
        if name in ('subscribe_events', 'unsubscribe_events'):
            streams_arg = body.get('streams') or ([body['stream']] if body.get('stream') else [])
            if not isinstance(streams_arg, list) or not streams_arg or any(not isinstance(s, str) or not s.strip() for s in streams_arg):
                raise ValueError('streams must be a non-empty list of stream names')
            event_type = body.get('type')
            if event_type is not None and (not isinstance(event_type, str) or not event_type.strip()):
                raise ValueError('type must be a non-empty string')
            equals = body.get('equals') or {}
            if not isinstance(equals, dict):
                raise ValueError('equals must be a JSON object')
            require_ack = body.get('require_ack', False)
            if not isinstance(require_ack, bool):
                raise ValueError('require_ack must be a boolean')
            loc = actor.get('locality', 'hosted')
            prov = actor.get('provider')
            remove = (name == 'unsubscribe_events')
            updated = []
            with dbs.transaction(service['root']) as db:
                for stream_name in dict.fromkeys(streams_arg):
                    sdef = dbs.require(db, 'streams', named(stream_name))
                    if not remove and not spawning.provider_permitted(loc, prov, spawning.effective_allowed_providers(sdef)):
                        raise ValueError('stream provider policy refuses subscription: ' + stream_name)
                    if stream_name.startswith('mailbox.'):
                        raise ValueError('mailbox streams are not agent inboxes')
                    sub_id = 'extsub.' + dbs.digest([sender, stream_name, event_type or '', equals,
                                                     bool(require_ack)])[:24]
                    existing = dbs.get(db, 'subscriptions', sub_id)
                    if remove:
                        if existing and existing.get('execution') == sender:
                            existing['enabled'] = False
                            dbs.put(db, 'subscriptions', sub_id, existing)
                            updated.append(existing)
                        else:
                            for row in dbs.objects(db, 'subscriptions'):
                                if row.get('target') == '__interactive__' and row.get('execution') == sender and row.get('stream') == stream_name and row.get('enabled', True):
                                    if (event_type is None or row.get('type') == event_type) and (not equals or row.get('equals', {}) == equals):
                                        row['enabled'] = False
                                        dbs.put(db, 'subscriptions', row['id'], row)
                                        updated.append(row)
                    else:
                        rec = {
                            'id': sub_id,
                            'stream': stream_name,
                            'target': '__interactive__',
                            'execution': sender,
                            'enabled': True,
                            **({'type': event_type} if event_type else {}),
                            **({'equals': equals} if equals else {}),
                            **({'require_ack': True} if require_ack else {}),
                        }
                        conflict = _find_conflicting_model_facing_subscription(db, rec)
                        if conflict is not None:
                            raise ValueError(
                                f"already subscribed to stream {stream_name} ({conflict['id']}); unsubscribe first before changing subscription"
                            )
                        dbs.put(db, 'subscriptions', sub_id, rec)
                        updated.append(rec)
            _notify_event(service)
            return {'subscriptions': updated}
        if name == 'ack_event':
            return ack_event(service, actor, body)
        if name == 'inbox':
            after = body.get('after', 0) or 0
            loc = actor.get('locality', 'hosted')
            prov = actor.get('provider')
            with contextlib.closing(dbs.reader(service['root'])) as db:
                subs = dbs.active_interactive_subscriptions(db, {sender})
                return [ev for ev in dbs.inbox_events(db, {sender}, after, subs)
                        if ((ev['stream'] == 'agent.messages' and ev['payload'].get('to') == sender)
                            or any(matches(sub, ev) for sub in subs))
                        and disclosure.readable(db, ev, loc, prov)]
        if name == 'spawn_ephemeral':
            from . import tool_views as _tool_views
            text = body.get('text', '')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('spawn_ephemeral requires text')
            station_id = body.get('station')
            if not station_id:
                with dbs.transaction(service['root']) as db:
                    parent, stations, _ = parentage.resolve(db, '__interactive__', sender)
                    station_id = parent['station']
                    if station_id not in stations:
                        dbs.put(db, 'stations', station_id, {'id': station_id, 'directory': binding['directory']})
            child = await spawn(
                service, '__interactive__', text, body.get('id') or dbs.identifier('spawn'),
                backend=body.get('backend'), station_id=station_id,
                include_history=body.get('include_event_history', False),
                configuration=_spawn_configuration(body),
                parent_job=sender,
                title=body.get('title'), budget_actor=sender, model_choice=body.get('model_choice'),
            )
            return _tool_views.job(child)
        if name == 'list_ephemera':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return _list_ephemera(db, actor, body, external_sender=sender)
        if name == 'ephemeral_status':
            from . import tool_views as _tool_views
            with contextlib.closing(dbs.reader(service['root'])) as db:
                job = _resolve_ephemeral(db, body['id'])
                current = lifecycle.current_job(db, job)
                if body.get('include_result') is True:
                    if current.get('parent') != '__interactive__' or current.get('parent_job') != sender:
                        raise ValueError('ephemeral job belongs to another identity')
            observed = await execution_state.snapshot(service, current['id'], runtime)
            with contextlib.closing(dbs.reader(service['root'])) as db:
                controls = dbs.execution_controls(db, current['id'])
            return _tool_views.job(current, observed, requested=job['id'], controls=controls)
        if name == 'read_transcript':
            from . import transcript_cli
            with contextlib.closing(dbs.reader(service['root'])) as db:
                job = _resolve_ephemeral(db, body['id'])
                current = lifecycle.current_job(db, job)
                if current.get('parent') != '__interactive__' or current.get('parent_job') != sender:
                    raise ValueError('ephemeral job belongs to another identity')
                jid = current['id']
                st = dbs.get(db, 'stations', current.get('station')) if current.get('station') else {}
                if st and st.get('sandbox'):
                    raise ValueError('transcript is unavailable')
            data = await runtime(service, f'instances/{jid}/transcript')
            messages = (data.get('data') or data).get('messages', []) if isinstance(data, dict) else data
            return {'id': jid, **transcript_cli.agent_selection(messages, body)}
        if name == 'control_ephemeral':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                job = _resolve_ephemeral(db, body['id'])
            return await _control_ephemeral_impl(
                service, job, body['action'], body.get('operation'), '__interactive__',
                hereditary=bool(body.get('hereditary')),
            )
        if name == 'reply':
            return await _reply_tool(service, actor, body, sender)
        if name == 'send_message':
            if body.get('attachments'):
                raise ValueError('Attachments require a managed dashboard chat sender')
            if not isinstance(body.get('to'), str) or not body['to']:
                raise ValueError('recipient is required')
            if not isinstance(body.get('text'), str):
                raise ValueError('message text must be a string')
            if body['to'] == chat.ADDRESS:
                event = await _hub_send(service, sender, body, binding, ephemeral.get('name'))
                if (not body.get('_skip_reply_mark')
                        and isinstance(body.get('reply_to'), str) and body['reply_to'].strip()):
                    with dbs.transaction(service['root']) as db:
                        reply_tracking.mark_handled(
                            db, sender, [body['reply_to'].strip()], reply_event_id=event['id'],
                        )
                return {**{k: event[k] for k in ('id', 'seq', 'stream', 'type', 'publisher', 'causation')},
                        'ok': True, 'accepted': True, 'to': chat.ADDRESS, 'delivery': 'delivered'}
            with contextlib.closing(dbs.reader(service['root'])) as db:
                resolved_to = body['to']
                target = dbs.get(db, 'identities', resolved_to)
                target_eph = dbs.get(db, 'ephemera', resolved_to)
                if not target and not target_eph:
                    key_lower = resolved_to.lower()
                    by_alias = [
                        e for e in dbs.objects(db, 'ephemera')
                        if e.get('state') != 'deleted'
                        and (e.get('slug') == resolved_to or e.get('title') == resolved_to or (e.get('name') or '').lower() == key_lower)
                    ]
                    if by_alias:
                        by_alias.sort(key=lambda x: x.get('updated_at', 0), reverse=True)
                        target_eph = by_alias[0]
                        resolved_to = target_eph['id']
                target_station_id = (target or target_eph or {}).get('station')
                if target_station_id:
                    ts = dbs.get(db, 'stations', target_station_id)
                    if ts and ts.get('sandbox'):
                        from cointos_scheduler import sandbox
                        if not sandbox.peer_allowed(ts['sandbox'], sender):
                            raise ValueError('recipient is unavailable')
                if resolved_to == 'user':
                    stream = 'user.messages'
                elif (target and target.get('state') != 'deleted') or (target_eph and target_eph.get('state') != 'deleted'):
                    stream = 'agent.messages'
                else:
                    raise ValueError('recipient is unavailable')
            event = publish(service, {'stream': stream, 'type': 'message.sent',
                'payload': {
                    'to': resolved_to, 'text': body['text'], 'reply_to': body.get('reply_to'),
                    **({'from_name': ephemeral.get('name')} if ephemeral.get('name') else {}),
                },
                'id': body.get('id'), 'causation': body.get('reply_to')}, sender)
            return {**{k: event[k] for k in ('id', 'seq', 'stream', 'type', 'publisher', 'causation') if k in event},
                    'ok': True, 'accepted': True, 'to': resolved_to, 'delivery': 'queued'}
        if name == 'emit_event':
            event = publish(service, body, sender)
            return {**{k: event[k] for k in ('id', 'seq', 'stream', 'type', 'publisher') if k in event}, 'accepted': True}
        raise ValueError('unsupported tool for external session: ' + str(name))
    with contextlib.closing(dbs.reader(service['root'])) as db:
        if actor['identity'] == '__interactive__' and actor.get('ephemeral'):
            identity = {
                'id': '__interactive__', 'state': 'active', 'station': None,
                'publish': ['*'],
                'backend_location': actor.get('locality', 'hosted'),
                'definition': {'tool_providers': []},
            }
        else:
            identity = backend_access.bind(db, dbs.require(db, 'identities', actor['identity']))
    # Native MCP discovery runs during creation/rebinding and must not depend on
    # the worker whose startup it is enabling. Calls still honor runtime holds.
    settling_job = actor['ephemeral'] and name == 'complete_job'
    parent_paused_ephemeral = actor['ephemeral'] and identity['state'] == 'paused'
    if identity['state']=='deleted' or (not catalog_request and identity['state']!='active' and not settling_job and not parent_paused_ephemeral):
        raise ValueError('identity is inactive')
    if not actor['ephemeral'] and identity['instance'] != actor['execution']:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            transition = dbs.get(db, 'context_controls', identity['id']) or {}
        if not (catalog_request and transition.get('state') == 'creating'
                and transition.get('execution') == actor['execution']):
            raise ValueError('execution has been retired')
    if actor['ephemeral']:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            ephemeral = dbs.require(db, 'ephemera', actor['execution'])
            is_evaluator = dbs.get(db, 'evaluations', actor['execution']) is not None
            hereditary_held = bool(_active_hereditary_holds(db, ephemeral['parent'], ephemeral.get('parent_job')))
        if not catalog_request:
            if hereditary_held and not settling_job:
                raise ValueError('ephemeral execution is not active in runtime')
            observed=await execution_state.snapshot(service,actor['execution'],runtime)
            if execution_state.job_view(ephemeral,observed)['state'] not in ('idle','queued','running','waiting'):
                raise ValueError('ephemeral execution is not active in runtime')
    if not catalog_request and not actor['ephemeral']:
        observed=await execution_state.snapshot(service,actor['execution'],runtime)
        if observed['phase'] not in ('idle','queued','running','waiting'):
            raise ValueError('identity execution is not active in runtime')
    sender = actor['execution'] if actor['ephemeral'] else actor['identity']
    with contextlib.closing(dbs.reader(service['root'])) as db:
        binding = dbs.require(db, 'stations', ephemeral.get('station', identity['station']) if actor['ephemeral'] else identity['station'])
    if not catalog_request:
        binding=dict(observed['instance'].get('station',binding))
    else:
        # Discovery cannot wait for the native worker it is starting. Include
        # actor-owned storage in its declared grants without contacting runtime.
        binding=dict(binding)
        folder=(service['root']/'ephemera'/ephemeral.get('origin',ephemeral['id']) if actor['ephemeral']
                else Path(identity['private_tree']).parent if identity.get('private_tree') else None)
        if folder is not None:
            for field in ('knowledge_read','knowledge_write'):
                binding[field]=list(dict.fromkeys([*binding.get(field,[]),str(folder)]))
            grants.validate_station_config(binding,[actor['identity']],service.get('config',{}))
    if service.get('config', {}).get('protected_roots'):
        denied = grants.forbidden_roots([actor['identity']], service.get('config', {}))
        if denied:
            binding['forbidden_roots'] = list(dict.fromkeys([*binding.get('forbidden_roots', []), *denied]))
    if name=='version':
        return tool_catalog_revision(service)
    providers = []
    for key in identity['definition'].get('tool_providers', []):
        provider = service['config'].get('tool_providers', {}).get(key)
        if not isinstance(provider,dict):continue
        try:
            adapter=importlib.import_module(provider['module'])
            bound=adapter.bind(provider,binding) if hasattr(adapter,'bind') else provider
            catalog=adapter.catalog(bound)
        except Exception as error:
            with dbs.transaction(service['root']) as db:
                status_key='tool_provider:'+identity['id']+':'+key
                status={'ok':False,'provider':key,'error':type(error).__name__}
                if dbs.get(db,'service_status',status_key)!=status:dbs.put(db,'service_status',status_key,status)
            continue
        with contextlib.closing(dbs.reader(service['root'])) as db:
            recovered=dbs.get(db,'service_status','tool_provider:'+identity['id']+':'+key)
        if recovered is not None:
            with dbs.transaction(service['root']) as db:
                db.execute("DELETE FROM objects WHERE kind='service_status' AND id=?",('tool_provider:'+identity['id']+':'+key,))
        providers.append((bound,adapter,catalog))
    granted=identity['definition'].get('agent_tools',binding.get('agent_tools',['*'])) if not actor['ephemeral'] else ephemeral.get('options',{}).get('agent_tools',identity['definition'].get('agent_tools',binding.get('agent_tools',['*'])))
    can_complete = actor['ephemeral'] and (
        ('*' in granted or 'complete_job' in granted)
        or (ephemeral.get('completion') == 'explicit' and not is_evaluator)
    )

    def allowed(tool_name):
        if tool_name == 'refresh_context':
            return not actor['ephemeral'] or context_control.local_job(ephemeral)
        if tool_name == 'reset_context':
            return not actor['ephemeral']
        if tool_name == 'complete_job':
            return can_complete
        if tool_name == 'set_priority' and not bool((service.get('config') or {}).get('allow_agent_priority_control', True)):
            return False
        if tool_name in ('send_message', 'inbox', 'list_identities'):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                if disclosure.public_contacts(db):
                    return True
        return '*' in granted or tool_name in granted
    provider_catalog=[item for _,_,catalog in providers for item in catalog if allowed(item['name'])]
    if name=='catalog':
        from .mcp import TOOLS
        persistent_only={'reset_context','schedule_event','schedules','cancel_schedule','pause_schedule','resume_schedule','reply','create_station'}
        return [item for item in TOOLS if allowed(item['name']) and
                not (actor['ephemeral'] and item['name'] in persistent_only)]+provider_catalog
    if name == 'provider_tools':return provider_catalog
    if not allowed(name):raise ValueError('agent tool is not granted')
    if name == 'refresh_context':
        return await _request_refresh(service, actor, body, ephemeral if actor['ephemeral'] else None)
    if name == 'reset_context':
        if actor['ephemeral']:
            raise ValueError('reset_context requires a persistent identity')
        if body:
            raise ValueError('reset_context takes no arguments')
        lock = service.setdefault('context_rollover_locks', {}).setdefault(actor['identity'], asyncio.Lock())
        async with lock:
            return context_control.request(service, actor['identity'], actor['execution'], '', allow_empty=True)
    if name=='complete_job':
        return await _complete_job(service, actor, body)
    if name in ('create_stream','configure_source','list_sources','remove_source'):
        return await _manage_event_resource(service, actor, identity, binding, name, body)
    if name == 'ack_event':
        return ack_event(service, actor, body)
    if name == 'create_station':
        return _create_agent_station(service, actor, identity, body)
    for provider,adapter,catalog in providers:
        if name in {item['name'] for item in catalog}:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                transfer = dbs.get(db, 'imports', identity['id'])
            if transfer and transfer['state'] != 'active':
                raise ValueError('provider calls are disabled until the staged identity is activated')
            result = await asyncio.to_thread(adapter.call, provider, name, body)
            if hasattr(adapter, 'events'):
                try:
                    for observation in adapter.events(provider, name, body, result):
                        publish(service, {'stream': provider['receipt_stream'], 'type': observation['type'],
                            'payload': {**observation['payload'], 'sender': sender}}, sender)
                except Exception as error:
                    warning={'receipt_warning':'Receipt publication failed after the provider returned. Preserve the effect status below; do not repeat an accepted effect.',
                             'receipt_error':type(error).__name__}
                    return {**result,**warning} if isinstance(result,dict) else {'result':result,**warning}
            return result
    if name=='obligations':
        return obligations.list_owned(service['root'],actor['identity'])
    if name=='finish_obligation':
        record=obligations.finish(service['root'],actor['identity'],body['id'])
        return {key:record[key] for key in ('id','identity','state','finished_at') if key in record}
    if name == 'read_previous_transcript':
        from . import transcript_cli
        with contextlib.closing(dbs.reader(service['root'])) as db:
            rows = db.execute(
                "SELECT rowid, body FROM objects WHERE kind='previous_transcripts' ORDER BY rowid ASC"
            ).fetchall()
            allowed = []
            for row in rows:
                item = json.loads(row['body'])
                if item['identity'] == actor['identity'] and (
                    not actor['ephemeral']
                    or item.get('job_origin') == ephemeral.get('origin', actor['execution'])
                ):
                    allowed.append((row['rowid'], item))
        if body.get('execution'):
            selected = next((item for _, item in allowed if item['execution'] == body['execution']), None)
        else:
            eligible = [(rid, item) for rid, item in allowed if actor['ephemeral'] or item['kind'] == 'persistent']
            selected = next((item for _, item in reversed(eligible) if item.get('successor') == actor['execution']), None)
            if selected is None and eligible:
                selected = max(eligible, key=lambda pair: (pair[1].get('retired_at') or 0.0, pair[0]))[1]
        if selected is None:
            raise ValueError('no authorized previous transcript')
        if selected.get('native'):
            data=await runtime(service,'instances/'+selected['execution']+'/transcript')
            inputs=await runtime(service,'instances/'+selected['execution']+'/requests')
            raw = {**data,'unfinished_inputs':[r for r in inputs if r['state'] not in ('complete','cancelled')]}
        else:
            raw = json.loads(Path(selected['path']).read_text())
        messages = (raw.get('data') or raw).get('messages', []) if isinstance(raw, dict) else raw
        raw_unfinished = raw.get('unfinished_inputs', []) if isinstance(raw, dict) else []
        unfinished = [{key:r.get(key) for key in ('id','state','mode','created_at')} for r in raw_unfinished if isinstance(r,dict)]
        return {'execution': selected['execution'], 'unfinished_inputs': unfinished,
                **transcript_cli.agent_selection(messages, body)}
    if name in ('schedule_event', 'schedules', 'cancel_schedule', 'pause_schedule', 'resume_schedule'):
        if actor['ephemeral']:
            raise ValueError('persistent schedules require a persistent identity')
        prefix = 'schedule.' + identity['id'] + '.'
        if name == 'schedules':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return [item for item in dbs.objects(db, 'sources') if item['id'].startswith(prefix)]
        supplied = named(body['id'])
        ident = supplied if supplied.startswith(prefix) else prefix + supplied
        if name in ('cancel_schedule', 'pause_schedule', 'resume_schedule'):
            return set_schedule_state(service, ident, name)
        if not isinstance(body.get('message'), str) or not body['message'].strip():
            raise ValueError('schedule needs the retained user instruction')
        spawn_mode = bool(body.get('spawn'))
        requested_backend = body.get('backend')
        if requested_backend == 'auto':
            requested_backend = None
        stream_name = ('agent.schedule.' + identity['id'] + '.' + supplied.removeprefix(prefix)) if spawn_mode else ('agent.schedule.' + identity['id'])
        source = {**{k: v for k, v in body.items() if k not in ('spawn', 'backend', 'station', 'instructions', 'notify_parent')},
                  'id': ident, 'owner': identity['id'], 'kind': 'timer', 'stream': stream_name, 'enabled': True, 'paused': False}
        if len([key for key in ('at', 'daily', 'every_seconds','cron') if key in source]) != 1:
            raise ValueError('select one schedule: at, daily, cron or every_seconds')
        if source.get('when') is not None:
            from . import event_resources
            r_roots = event_resources.read_roots(binding)
            f_roots = event_resources.forbidden_roots(binding)
            if r_roots is not None:
                source['read_roots'] = r_roots
            if f_roots:
                source['forbidden_roots'] = f_roots
        sources.timer(source, None, time.time())
        allowed_provs = spawning.effective_allowed_providers(identity)
        if spawn_mode and requested_backend:
            backends = await runtime(service, 'backends')
            if requested_backend not in backends:
                raise ValueError('unknown backend: ' + str(requested_backend))
            if not spawning.backend_permitted(requested_backend, backends[requested_backend], allowed_providers=allowed_provs):
                raise ValueError('provider-restricted identity cannot schedule backend: ' + str(requested_backend))
        with dbs.transaction(service['root']) as db:
            stream = source['stream']
            existing_stream = spawning.normalize_providers(dbs.get(db, 'streams', stream) or {'id': stream})
            stream_ap = spawning.intersect_allowed_providers(existing_stream, identity)
            dbs.put(db, 'streams', stream, {
                **existing_stream, 'id': stream, 'owner': identity['id'],
                **({'allowed_providers': stream_ap} if stream_ap is not None else {}),
            })
            if spawn_mode:
                sub = {
                    'id': stream, 'stream': stream, 'target': identity['id'], 'action': 'spawn',
                    'job': {
                        'name': supplied, 'brief': body['message'],
                        'backend': requested_backend, 'station_id': body.get('station'),
                        'configuration': {
                            **({'instructions': body['instructions']} if body.get('instructions') else {}),
                            'notify_parent': body.get('notify_parent', True),
                        },
                    },
                }
                dbs.put(db, 'subscriptions', stream, sub)
            else:
                for row in dbs.active_subscriptions_for_stream(db, stream):
                    if (
                        row.get('id') != stream
                        and row.get('target') == identity['id']
                        and not row.get('execution')
                        and _is_model_facing_subscription(row)
                    ):
                        row['enabled'] = False
                        dbs.put(db, 'subscriptions', row['id'], row)
                dbs.put(db, 'subscriptions', stream, {'id': stream, 'stream': stream, 'target': identity['id']})
            prior = dbs.get(db, 'sources', ident)
            schedule_keys = ('at', 'daily', 'every_seconds', 'cron', 'timezone', 'missed')
            if prior is None or any(prior.get(k) != source.get(k) for k in schedule_keys):
                db.execute("DELETE FROM objects WHERE kind IN ('cursors','source_status') AND id=?", (ident,))
            saved=dbs.put(db, 'sources', ident, source)
        if service.get('wake'):service['wake'].set()
        _notify_sources(service)
        return {'enabled':saved.get('enabled',True),'spawn':spawn_mode,**({'backend':body.get('backend')} if spawn_mode and body.get('backend') else {}),
                **{key:saved[key] for key in ('id','stream','at','daily','every_seconds','cron','timezone','missed','when') if key in saved}}
    if name == 'attachment_route':
        from . import attachment_routing
        with dbs.transaction(service['root']) as db:
            return attachment_routing.add_rule(db, rule_id=named(body['id']), identity=identity['id'], destination=body['destination'],
                                               kinds=body.get('kinds'), match_captionless_only=body.get('captionless_only', True))
    if name == 'attachment_route_stop':
        from . import attachment_routing
        with dbs.transaction(service['root']) as db:
            return attachment_routing.stop_rule(db, named(body['id']), identity=identity['id'])
    if name == 'attachment_status':
        from . import attachment_routing
        with contextlib.closing(dbs.reader(service['root'])) as db:
            return attachment_routing.status(db, identity=identity['id'])
    if name == 'attachment_retry':
        from . import attachment_routing
        with dbs.transaction(service['root']) as db:
            return attachment_routing.retry_failed(db, identity=identity['id'])
    if name == 'report_result':
        from . import report_dedup
        with dbs.transaction(service['root']) as db:
            return report_dedup.record_or_check(db, identity=identity['id'], location=body['location'], milestone=body['milestone'], summary=body.get('summary', ''))
    if name == 'read_event':
        folder = service['root'] / 'ephemera' / ephemeral.get('origin',actor['execution']) if actor['ephemeral'] else event_context.identity_directory(service['root'], identity)
        return read_archived_event(service, folder, body)
    if name == 'list_subscriptions':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            return [{k:v for k,v in row.items() if k in
                     ('id','stream','enabled','type','equals','delivery_mode','condition','result_stream','result_type','require_ack','action')}
                    for row in dbs.objects(db,'subscriptions')
                    if row.get('target') == identity['id'] and
                    (row.get('execution') == actor['execution'] if actor['ephemeral'] else
                     not row.get('execution') or row.get('execution') == actor['execution'])]
    if name in ('subscribe_events','unsubscribe_events'):
        if name=='subscribe_events' and body.get('condition'):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                parent,stations,_=parentage.resolve(db,actor['identity'],actor['execution'] if actor['ephemeral'] else None)
            backends = await runtime(service, 'backends')
            evaluator = spawning.resolve(service['config'], parent, stations, backends,
                backend=body.get('evaluator_backend'), station_id=body.get('evaluator_station'))
            info = backends[evaluator['backend']]
            provider = spawning.backend_provider(evaluator['backend'], info)
            with contextlib.closing(dbs.reader(service['root'])) as db:
                for stream in body.get('streams', []):
                    limits = spawning.effective_allowed_providers(dbs.require(db, 'streams', stream))
                    if not spawning.provider_permitted(info['location'], provider, limits):
                        raise ValueError('local-only or provider-restricted stream cannot be disclosed to evaluator')
        subscriptions=event_subscriptions(service,actor,body,remove=name=='unsubscribe_events')
        return {'subscriptions':subscriptions}
    if name == 'emit_event':
        if '*' not in identity['publish'] and body['stream'] not in identity['publish']:
            raise ValueError('stream publication is not granted')
        event=publish(service, body, sender)
        return {**{key:event[key] for key in ('id','seq','stream','type','publisher','causation') if key in event},'accepted':True}
    if name == 'reply':
        if actor['ephemeral']:
            raise ValueError('reply requires a persistent identity')
        return await _reply_tool(service, actor, body, sender)
    if name == 'raise_alarm':
        if actor['ephemeral']:
            parent_ref = (ephemeral.get('parent_job') if isinstance(ephemeral, dict) else None) or (identity['id'] if identity else 'your parent')
            raise ValueError(f'ephemeral jobs cannot raise_alarm directly; escalate to your parent ({parent_ref}) via send_message')
        message = body.get('message')
        if not isinstance(message, str) or not message.strip():
            raise ValueError('raise_alarm requires a non-empty message string')
        title = body.get('title')
        if title is not None and not isinstance(title, str):
            raise ValueError('raise_alarm title must be a string')
        clean_title = (title or '').strip() or 'Emergency Alarm'
        clean_message = message.strip()
        with dbs.transaction(service['root']) as db:
            chat.ensure_mailbox(db)
        event = publish(service, {
            'stream': chat.STREAM,
            'type': 'message.sent',
            'payload': {
                'to': chat.ADDRESS,
                'text': f'🚨 {clean_title}: {clean_message}',
                'alarm': True,
                'alarm_title': clean_title,
                'alarm_message': clean_message,
            },
            'id': body.get('id'),
        }, sender)
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'emergency_alarms', f"alarm:{event['seq']}", {
                'id': f"alarm:{event['seq']}",
                'seq': event['seq'],
                'event_id': event['id'],
                'sender': sender,
                'title': clean_title,
                'status': 'pending',
                'created_at': time.time(),
            })
        timeout = float(service['config'].get('alarm_confirm_seconds', 75.0))
        if timeout > 0:
            task = asyncio.create_task(_watch_alarm_confirmation(service, event['seq'], sender, clean_title, timeout))
            service.setdefault('stream_tasks', set()).add(task)
            task.add_done_callback(lambda t: service.get('stream_tasks', set()).discard(t))
        return {**{key: event[key] for key in ('id', 'seq', 'stream', 'type', 'publisher') if key in event},
                'ok': True, 'accepted': True, 'alarm': True, 'to': chat.ADDRESS, 'delivery': 'delivered'}
    if name == 'read_attachment' or (name == 'send_message' and body.get('attachments')):
        # The raw store is not a station import path, even under an enclosing filesystem grant.
        binding['forbidden_roots'] = [*binding.get('forbidden_roots', []), str(service['root'] / 'chat-attachments')]
    if name == 'read_attachment':
        return await asyncio.to_thread(chat_media.read_attachment, service, binding, actor, identity, sender, body)
    if name == 'send_message':
        if not isinstance(body.get('to'), str) or not body['to']:
            raise ValueError('recipient is required')
        if body.get('attachments') and body['to'] not in (chat.ADDRESS, 'user'):
            raise ValueError('Attachments require recipient "user" or mailbox:dashboard-chat')
        if not isinstance(body.get('text', '' if body.get('attachments') else None), str):
            raise ValueError('message text must be a string')
        with contextlib.closing(dbs.reader(service['root'])) as db:
            is_public_contact = body['to'] in disclosure.public_contacts(db)
        if '*' not in granted and 'send_message' not in granted and not is_public_contact:
            raise ValueError('agent tool is not granted for this recipient')
        if binding.get('sandbox') and not is_public_contact:
            from cointos_scheduler import sandbox
            if not sandbox.peer_allowed(binding['sandbox'], body['to']):
                raise ValueError('recipient is unavailable')
        if body['to'] == chat.ADDRESS or (body['to'] == 'user' and body.get('attachments')):
            if actor.get('ephemeral'):
                if body['to'] == 'user':
                    parent_ref = (ephemeral.get('parent_job') if isinstance(ephemeral, dict) else None) or (identity['id'] if identity else 'your parent')
                    raise ValueError(
                        f'ephemeral jobs cannot send_message to "user" directly; '
                        f'send_message to your parent ({parent_ref}) or call complete_job instead'
                    )
                ep_origin = (ephemeral.get('origin') if isinstance(ephemeral, dict) else None) or sender
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    direct_user = db.execute(
                        "SELECT 1 FROM events WHERE stream='agent.messages' AND type='message.sent' "
                        "AND publisher=? AND json_extract(payload,'$.to') IN (?, ?) LIMIT 1",
                        (chat.ADDRESS, sender, ep_origin),
                    ).fetchone()
                if not direct_user:
                    parent_ref = (ephemeral.get('parent_job') if isinstance(ephemeral, dict) else None) or (identity['id'] if identity else 'your parent')
                    raise ValueError(
                        f'ephemeral jobs cannot send_message to "{chat.ADDRESS}" unless messaged directly there; '
                        f'report to your parent ({parent_ref}) via send_message or complete_job instead'
                    )
            hub_body = {**body, 'to': chat.ADDRESS} if body['to'] == 'user' else body
            event = await _hub_send(service, sender, hub_body, binding,
                                    ephemeral.get('name') if actor['ephemeral'] else None)
            if (not actor['ephemeral'] and not body.get('_skip_reply_mark')
                    and isinstance(body.get('reply_to'), str) and body['reply_to'].strip()):
                with dbs.transaction(service['root']) as db:
                    reply_tracking.mark_handled(
                        db, identity['id'], [body['reply_to'].strip()], reply_event_id=event['id'],
                    )
            return {**{key: event[key] for key in ('id', 'seq', 'stream', 'type', 'publisher', 'causation')},
                    'ok': True, 'accepted': True, 'to': body['to'], 'delivery': 'delivered'}
        with contextlib.closing(dbs.reader(service['root'])) as db:
            prior = _replayed_message(db, sender, body)
            if prior is not None:
                return {**{key:prior[key] for key in ('id','seq','stream','type','publisher','causation') if key in prior},
                        'ok':True,'accepted':True,'to':prior['payload']['to'],'delivery':'queued'}
            resolved_to = body['to']
            target = dbs.get(db, 'identities', resolved_to)
            ephemeral = dbs.get(db, 'ephemera', resolved_to)
            if not target and not ephemeral and resolved_to != 'user' and not resolved_to.startswith('mailbox:'):
                key_lower = resolved_to.strip().lower()
                by_alias = [
                    e for e in dbs.objects(db, 'ephemera')
                    if e.get('state') != 'deleted'
                    and (e.get('name') or '').strip().lower() == key_lower
                ]
                owned = [e for e in by_alias if parentage.owns(actor, e, db)]
                candidates = owned or by_alias
                if candidates:
                    candidates.sort(key=lambda x: x.get('updated_at', x.get('created_at', 0)), reverse=True)
                    ephemeral = candidates[0]
                    resolved_to = ephemeral['id']
            if ephemeral:
                ephemeral = lifecycle.current_job(db, ephemeral)
                resolved_to = ephemeral['id']
            target_station_id = (target or ephemeral or {}).get('station')
            if target_station_id:
                target_station = dbs.get(db, 'stations', target_station_id)
                if target_station and target_station.get('sandbox'):
                    from cointos_scheduler import sandbox
                    if not sandbox.peer_allowed(target_station['sandbox'], sender) and not disclosure.public_contact_reply(db, sender, resolved_to, body.get('reply_to')):
                        raise ValueError('recipient is unavailable')
            if resolved_to == 'user':
                if actor.get('ephemeral'):
                    parent_ref = identity['id'] if identity else 'your parent identity'
                    raise ValueError(
                        f'ephemeral jobs cannot send_message to "user" directly; '
                        f'send_message to your parent ({parent_ref}) or call complete_job instead'
                    )
                stream = 'user.messages'
            elif resolved_to.startswith('mailbox:'):
                mailbox = resolved_to[8:]
                dbs.require(db, 'mailboxes', mailbox)
                stream = 'mailbox.' + mailbox
            elif target and target['state'] != 'deleted':
                stream = 'agent.messages'
            elif ephemeral and ephemeral.get('state') != 'deleted':
                stream = 'agent.messages'
            else:
                raise ValueError('recipient is unavailable')
            sender_name = None
            if actor.get('ephemeral'):
                sender_rec = dbs.get(db, 'ephemera', sender)
                if isinstance(sender_rec, dict) and sender_rec.get('name'):
                    sender_name = sender_rec['name']
        event=publish(service, {'stream': stream, 'type': 'message.sent',
            'payload': {
                'to': resolved_to, 'text': body['text'], 'reply_to': body.get('reply_to'),
                **({'from_name': sender_name} if sender_name else {}),
            },
            'id': body.get('id'), 'causation': body.get('reply_to')}, sender)
        if ((resolved_to == 'user' or resolved_to.startswith('mailbox:'))
                and not actor['ephemeral'] and not body.get('_skip_reply_mark')
                and isinstance(body.get('reply_to'), str) and body['reply_to'].strip()):
            with dbs.transaction(service['root']) as db:
                reply_tracking.mark_handled(
                    db, identity['id'], [body['reply_to'].strip()], reply_event_id=event['id'],
                )
        return {**{key:event[key] for key in ('id','seq','stream','type','publisher','causation') if key in event},
                'ok':True,'accepted':True,'to':resolved_to,'delivery':'queued'}
    if name == 'inbox':
        raw_after = body.get('after', 0)
        if raw_after is None:
            after = 0
        elif type(raw_after) is int and raw_after >= 0:
            after = raw_after
        else:
            print(f'cointos.service: ignoring unusable inbox after={raw_after!r}; using default 0', file=sys.stderr)
            after = 0
        with contextlib.closing(dbs.reader(service['root'])) as db:
            location=disclosure.execution_location(db,identity,actor['execution'] if actor['ephemeral'] else None)
            if actor['ephemeral']:
                origin = ephemeral.get('origin', sender)
                recipients = {
                    row[0] for row in db.execute(
                        "SELECT id FROM objects WHERE kind='ephemera' "
                        "AND COALESCE(json_extract(body, '$.origin'), id) = ?",
                        (origin,),
                    )
                } or {sender}
            else:
                recipients = {sender}
            return [event for event in dbs.inbox_events(db, recipients, after)
                    if disclosure.readable(db,event,location)]
    if name == 'list_streams':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            location = disclosure.execution_location(db, identity, actor['execution'] if actor['ephemeral'] else None)
            provider = disclosure.execution_provider(db, identity, actor['execution'] if actor['ephemeral'] else None)
            return [stream for stream in dbs.objects(db, 'streams')
                    if ('*' in identity['publish'] or stream['id'] in identity['publish'])
                    and spawning.provider_permitted(location, provider, spawning.effective_allowed_providers(stream))]
    if name == 'session_info':
        inst = (observed.get('instance') or {}) if isinstance(observed, dict) else {}
        if actor['ephemeral']:
            opts = (ephemeral.get('options') or {}) if isinstance(ephemeral, dict) else {}
            eff_priority = inst.get('priority', opts.get('priority', 1))
        else:
            eff_priority = inst.get('priority', priorities.identity(service['config'], identity['definition']))
        return {
            'id': sender, 'identity': identity['id'], 'ephemeral': bool(actor['ephemeral']),
            'station': binding.get('directory'),
            'priority': eff_priority,
            'priority_control_enabled': bool((service.get('config') or {}).get('allow_agent_priority_control', True)),
        }
    if name == 'set_priority':
        if not bool((service.get('config') or {}).get('allow_agent_priority_control', True)):
            raise ValueError('agent priority control is disabled by operator configuration')
        if 'weight' in body:
            raise ValueError('weight is no longer supported; use priority')
        prio = body.get('priority')
        if isinstance(prio, bool) or not isinstance(prio, (int, float)) or not math.isfinite(prio) or prio <= 0:
            raise ValueError('priority must be a positive finite number')
        updates = {'priority': float(prio)}
        target_child = None
        if body.get('id'):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                child = _resolve_ephemeral(db, body['id'], actor=actor)
                target_child = lifecycle.current_job(db, child)
            if target_child.get('driver') == 'external':
                raise ValueError('external interactive sessions do not support runtime priority control')
            target_exec = target_child['id']
        else:
            target_exec = actor['execution']
        await runtime(service, 'instances/' + target_exec + '/configuration', updates)
        with dbs.transaction(service['root']) as db:
            if target_child is not None or actor['ephemeral']:
                rec = dbs.require(db, 'ephemera', target_exec)
                opts = dict(rec.get('options') or {})
                opts['priority'] = updates['priority']
                opts.pop('weight', None)
                rec['options'] = opts
                dbs.put(db, 'ephemera', target_exec, rec)
            else:
                rec = dbs.require(db, 'identities', identity['id'])
                defn = dict(rec.get('definition') or {})
                defn['priority'] = updates['priority']
                defn.pop('weight', None)
                rec['definition'] = defn
                dbs.put(db, 'identities', identity['id'], rec)
                config_path = event_context.identity_directory(service['root'], rec) / 'agent.json'
                if config_path.is_file():
                    config = json.loads(config_path.read_text())
                    config['priority'] = updates['priority']
                    config.pop('weight', None)
                    event_context.atomic(config_path, json.dumps(config, indent=2) + '\n')
        return {'ok': True, 'id': target_exec, 'priority': updates['priority']}
    if name == 'list_identities':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            public_contacts = disclosure.public_contacts(db)
        if '*' not in granted and 'list_identities' not in granted:
            return {'identities': [{'id': p, 'kind': 'peer'} for p in sorted(public_contacts)], 'ephemera': []}
        if binding.get('sandbox'):
            from cointos_scheduler import sandbox
            allowed_peers = set(sandbox.validate(binding['sandbox'])['allowed_peers']) | public_contacts
            return {'identities': [{'id': p, 'kind': 'peer'} for p in sorted(allowed_peers)], 'ephemera': []}
        with contextlib.closing(dbs.reader(service['root'])) as db:
            stations_map = {s['id']: s for s in dbs.objects(db, 'stations')}
            idents = [
                {'id': item['id'], 'kind': 'persistent', 'state': item.get('state'), 'station': item.get('station')}
                for item in dbs.objects(db, 'identities')
                if item.get('state') != 'deleted' and not (stations_map.get(item.get('station')) or {}).get('sandbox')
            ]
            from . import external_sessions
            exts = [
                {'id': item['id'], 'kind': 'ephemeral', 'driver': item.get('driver', 'managed'), 'state': item.get('state'),
                 'title': item.get('title'), 'directory': item.get('directory'), 'created_at': item.get('created_at'),
                 'provider': item.get('provider'), 'locality': item.get('backend_location')}
                for item in dbs.objects(db, 'ephemera')
                if item.get('state') in ('active', 'running', 'idle', 'queued', 'waiting')
                and (item.get('driver') != 'external' or external_sessions.is_alive(item))
                and not (stations_map.get(item.get('station')) or {}).get('sandbox')
            ]
        return {'identities': idents, 'ephemera': exts}
    if name in ('list_backends', 'get_provider_usage'):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            parent, stations, _ = parentage.resolve(db, actor['identity'], actor['execution'] if actor['ephemeral'] else None)
        return await _spawn_backend_catalog(service, body, parent, stations, usage_only=name == 'get_provider_usage')
    if name == 'list_metrics':
        from . import system_metrics
        return await asyncio.to_thread(
            system_metrics.catalog,
            include_values=bool(body.get('include_values', True)),
            group=body.get('group'),
            service=service,
        )
    if name == 'list_ephemera':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            return _list_ephemera(db, actor, body)
    if name=='revive_ephemeral':
        with contextlib.closing(dbs.reader(service['root'])) as db:
            child = _resolve_ephemeral(db, body['id'], actor=actor)
        from . import tool_views
        return tool_views.job(await revive_ephemeral(service,actor['identity'],{**body, 'id': child['id']}))
    if name in ('ephemeral_status','control_ephemeral'):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            child = _resolve_ephemeral(db, body['id'], actor=actor)
            current=lifecycle.current_job(db,child)
        if name=='control_ephemeral':
            return await _control_ephemeral_impl(
                service, child, body.get('action'), body.get('operation'), actor['identity'],
                hereditary=bool(body.get('hereditary')),
            )
        observed=await execution_state.snapshot(service,current['id'],runtime)
        with contextlib.closing(dbs.reader(service['root'])) as db:
            controls=dbs.execution_controls(db, current['id'])
        from . import tool_views
        return tool_views.job(current,observed,requested=child['id'],controls=controls)
    if name == 'read_transcript':
        from . import transcript_cli
        with contextlib.closing(dbs.reader(service['root'])) as db:
            child = _resolve_ephemeral(db, body['id'], actor=actor)
            current = lifecycle.current_job(db, child)
        data = await runtime(service, f"instances/{current['id']}/transcript")
        messages = (data.get('data') or data).get('messages', []) if isinstance(data, dict) else data
        return {'id': current['id'], **transcript_cli.agent_selection(messages, body)}
    if name == 'spawn_ephemeral':
        from . import tool_views
        child = await spawn(
            service, actor['identity'], body['text'], body.get('id') or dbs.identifier('spawn'),
            backend=body.get('backend'), station_id=body.get('station'),
            include_history=body.get('include_event_history', False), configuration=_spawn_configuration(body),
            parent_job=actor['execution'] if actor['ephemeral'] else None, title=body.get('title'),
            budget_actor=actor['execution'], model_choice=body.get('model_choice'),
        )
        return tool_views.job(child)
    if name == 'report_evaluation':
        result=evaluation_report(service, actor, body)
        if ephemeral.get('completion')=='explicit':
            await execution_state.control(service,actor['execution'],'complete','evaluation:'+actor['execution'],runtime,
                result=dbs.canonical(body))
        return result
    raise ValueError('unknown agent tool')


def _source_state(service, ident):
    """Share one read across watch setup and polling, invalidated by any write."""
    revision = dbs.file_revision(Path(service['root']) / 'events.sqlite3')
    cache = service.setdefault('_source_state', {})
    cached = cache.get(ident)
    if revision is None or not cached or cached[0] != revision:
        with contextlib.closing(dbs.reader(service['root'])) as db:
            rows = dict(db.execute("SELECT kind,body FROM objects WHERE id=? "
                                   "AND kind IN ('sources','cursors','source_status')", (ident,)))
        if not rows.get('sources'):
            cache.pop(ident, None)
            return None, None, None
        cached = cache[ident] = (revision, rows)
    # Plugin code may mutate arguments. Keep the cached representation immutable.
    return tuple(json.loads(cached[1].get(k, 'null')) for k in ('sources','cursors','source_status'))


async def poll_source(service, source):
    lock = service['source_locks'].setdefault(source['id'], asyncio.Lock())
    async with lock:
        source, cursor, prev_status = _source_state(service, source['id'])
        if source is None or not source.get('enabled', True):
            return None
        try:
            poll_cfg = {**source, '_service': service} if source.get('kind') in ('timer', 'metric') else source
            observations, following = await asyncio.to_thread(sources.poll, poll_cfg, cursor, time.time())
            now = time.time()
            needs_status_write = (
                not isinstance(prev_status, dict)
                or prev_status.get('ok') is not True
                or (now - float(prev_status.get('observed_at') or 0)) >= 300.0
            )
            if not observations and following == cursor and not needs_status_write:
                return cursor
            published_events = []
            with dbs.transaction(service['root']) as db:
                if dbs.get(db,'sources',source['id'])!=source:return
                for observation in observations:
                    epoch=str(source['generation'])+':' if 'generation' in source else ''
                    published_events.append(publish_tx(db, source['stream'], observation['type'], observation['payload'],
                        'source:' + source['id'], 'source:' + source['id'] + ':' + epoch + observation['key']))
                if following != cursor:
                    dbs.put(db, 'cursors', source['id'], following)
                if observations or needs_status_write:
                    dbs.put(db, 'source_status', source['id'], {'ok': True, 'observed_at': now})
            if published_events:
                if service.get('wake') is not None:
                    service['wake'].set()
                for ev in published_events:
                    _notify_event(service, ev)
            return following
        except Exception as error:
            err_str = str(error)
            if isinstance(prev_status, dict) and prev_status.get('ok') is False and prev_status.get('error') == err_str and (time.time() - float(prev_status.get('observed_at') or 0)) < 300.0:
                return cursor
            with dbs.transaction(service['root']) as db:
                if dbs.get(db,'sources',source['id'])!=source:return
                dbs.put(db, 'source_status', source['id'], {'ok': False, 'error': err_str, 'observed_at': time.time()})
            return cursor


async def sources_tick(service):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        configured = dbs.objects(db, 'sources')
    await asyncio.gather(*(poll_source(service, source) for source in configured if source.get('enabled', True)))


def _is_permanent_rejection(error):
    return isinstance(error, ValueError) and not str(error).startswith(('HTTP 5', 'HTTP 404', 'HTTP 408', 'HTTP 409', 'HTTP 429'))


def validate_station_fields(station, *, require_directory=False):
    if not isinstance(station, dict):
        raise ValueError('station must be a mapping')
    if require_directory:
        raw = station.get('directory')
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError('station directory must exist')
        try:
            path = Path(raw).expanduser().resolve(strict=True)
        except OSError as error:
            raise ValueError('station directory must exist') from error
        if not path.is_dir():
            raise ValueError('station directory must exist')
        station['directory'] = str(path)
    for field_name in ('tools', 'agent_tools'):
        if field_name in station:
            value = station[field_name]
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise ValueError(f'station {field_name} must be a string list')
    if 'mcp' in station and not isinstance(station['mcp'], dict):
        raise ValueError('station mcp must be a mapping')
    for field_name in ('filesystem_roots', 'read_paths', 'knowledge_read', 'knowledge_write', 'forbidden_roots'):
        if field_name in station:
            value = station[field_name]
            if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() or '\x00' in item for item in value):
                raise ValueError(f'station {field_name} must be a list of paths')
    for field_name in ('knowledge', 'local_only'):
        if field_name in station and type(station[field_name]) is not bool:
            raise ValueError(f'station {field_name} must be boolean')
    if require_directory and station.get('knowledge', True) and station.get('knowledge_project'):
        kp = station['knowledge_project']
        if not isinstance(kp, str) or not (Path(kp).expanduser() / '.knowledge').is_dir():
            raise ValueError('configured knowledge_project has no knowledge tree')
    if 'sandbox' in station and station['sandbox'] is not None:
        from cointos_scheduler import sandbox
        station['sandbox'] = sandbox.validate(station['sandbox'])
    return station


def _identity_instance_payload(service, record, station):
    body = record['definition']
    return {'id': record['instance'], 'backend': record['backend'],
        'station': station_binding(service, station, record['instance'], event_context.identity_knowledge(service['root'], record), lineage=[record['id']]),
        'compaction': record['compaction'],
        'priority': priorities.identity(service['config'], body), 'title': body.get('name', record['id']),
        **({'local_agent_exempt': bool(body['local_agent_exempt'])} if 'local_agent_exempt' in body else {}),
        **({'privacy': body['privacy']} if 'privacy' in body else {}),
        **({'history': body['history']} if 'history' in body else {})}


async def _activate_identity(service, record):
    with dbs.transaction(service['root']) as db:
        current=dbs.require(db,'identities',record['id'])
        action={'paused':'pause','stopped':'stop','deleted':'delete'}.get(current['state'])
        if action:
            operation='create:'+current['instance']+':'+action
            execution_state.stage_control(db,service,current['instance'],action,operation)
    if action:
        await execution_state.control(service,current['instance'],action,operation,runtime)
    with dbs.transaction(service['root']) as db:
        active=dbs.require(db,'identities',record['id'])
        active['admission']='accepted';active.pop('error',None)
        if active['state']=='creating':active['state']='active'
        dbs.put(db,'identities',active['id'],active)
        if dbs.get(db,'subscriptions','messages.'+active['id']) is None:
            dbs.put(db,'subscriptions','messages.'+active['id'],{'id':'messages.'+active['id'],'stream':'agent.messages',
                'type':'message.sent','target':active['id'],'equals':{'payload.to':active['id']}})
        lifecycle.ensure_subscriptions(db)
        ensure_system_subscriptions(db,active)
    return active


def _cleanup_creating_identity(service, ident, instance):
    with dbs.transaction(service['root']) as db:
        current = dbs.get(db, 'identities', ident)
        if current and current.get('admission', current.get('state')) == 'creating':
            db.execute("DELETE FROM objects WHERE kind='identities' AND id=?", (ident,))
            db.execute("DELETE FROM objects WHERE kind='actors' AND id=?", (instance,))


IDENTITY_SCHEDULING_RETRY_SECONDS = 60


async def reconcile_identity_scheduling(service):
    """Push configured identity lottery weights onto live executions once per start."""
    with contextlib.closing(dbs.reader(service['root'])) as db:
        live = [item for item in dbs.objects(db, 'identities')
                if item.get('state') not in ('creating', 'deleted') and item.get('admission') != 'creating']
    try:
        for record in live:
            try:
                await runtime(service, 'instances/' + record['instance'] + '/configuration',
                              {'priority': priorities.identity(service['config'], record['definition']),
                               'local_agent_exempt': bool(record['definition'].get('local_agent_exempt', False))})
            except Exception as error:
                if not lifecycle.not_found(error):
                    raise
    except Exception as error:
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'service_status', 'identity_scheduling',
                    {'ok': False, 'error': str(error), 'at': time.time()})
        service['identity_scheduling_retry_at'] = time.monotonic() + IDENTITY_SCHEDULING_RETRY_SECONDS
        return
    with dbs.transaction(service['root']) as db:
        dbs.put(db, 'service_status', 'identity_scheduling', {'ok': True, 'at': time.time()})
    service['identity_scheduling_synced'] = True


async def reconcile_creating_identities(service):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        creating = [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM objects WHERE kind='identities' AND "
            "(json_extract(body,'$.state')='creating' OR json_extract(body,'$.admission')='creating')")]
    for record in creating:
        absent = False
        try:
            try:
                await execution_state.snapshot(service,record['instance'],runtime)
            except Exception as error:
                if not lifecycle.not_found(error):raise
                absent = True
            if absent:
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    station = dbs.require(db, 'stations', record['station'])
                payload = _identity_instance_payload(service, record, station)
                await runtime(service, 'instances', payload)
            await _activate_identity(service, record)
        except Exception as error:
            cleanup = False
            if absent and _is_permanent_rejection(error):
                # A failed create acknowledgement can race a committed lower
                # execution. Delete upper admission only while absence is known.
                try:
                    await execution_state.snapshot(service,record['instance'],runtime)
                except Exception as probe_error:
                    cleanup = lifecycle.not_found(probe_error)
            if cleanup:
                _cleanup_creating_identity(service, record['id'], record['instance'])
                with dbs.transaction(service['root']) as db:
                    dbs.put(db, 'service_status', 'identity_create_error:' + record['id'],
                            {'ok': False, 'identity': record['id'], 'error': str(error), 'at': time.time()})
            else:
                with dbs.transaction(service['root']) as db:
                    current = dbs.get(db, 'identities', record['id'])
                    if current and current.get('admission', current.get('state')) == 'creating':
                        current['error'] = str(error)
                        dbs.put(db, 'identities', record['id'], current)


async def _restore_runtime_state(service, instance, ident, target_state, control_id):
    action = {'active': 'resume', 'paused': 'pause'}.get(target_state)
    if action is None:
        return
    try:
        await execution_state.control(service,instance,action,control_id,runtime)
    except Exception:
        with dbs.transaction(service['root']) as db:
            execution_state.stage_control(db, service, instance, action, control_id)


async def _rollback_backend_change(service, existing, error, *, stopped=False):
    ident = existing['identity']
    instance = existing['instance']
    operation = existing['id']
    target_state = existing.get('previous_state', 'active')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        current_identity = dbs.get(db, 'identities', ident)
    if current_identity and current_identity.get('state') in ('deleted', 'paused', 'stopped'):
        target_state = current_identity['state']
    if stopped and target_state in ('active', 'paused'):
        await _restore_runtime_state(service, instance, ident, target_state, operation + '.rollback.' + {'active': 'resume', 'paused': 'pause'}[target_state])
    with dbs.transaction(service['root']) as db:
        identity = dbs.get(db, 'identities', ident)
        if identity and identity.get('state') == 'reconfiguring':
            identity['state'] = target_state
            dbs.put(db, 'identities', ident, identity)
        receipt = dbs.get(db, 'backend_changes', operation) or dict(existing)
        receipt.update(state='failed', error=str(error))
        dbs.put(db, 'backend_changes', operation, receipt)


def _record_backend_change_error(service, operation, error):
    with dbs.transaction(service['root']) as db:
        receipt = dbs.get(db, 'backend_changes', operation)
        if receipt and receipt.get('state') == 'applying':
            receipt['error'] = str(error)
            dbs.put(db, 'backend_changes', operation, receipt)


async def _apply_backend_change(service, existing, backends):
    ident = existing['identity']
    instance = existing['instance']
    operation = existing['id']
    with contextlib.closing(dbs.reader(service['root'])) as db:
        identity = dbs.require(db, 'identities', ident)
        station = dbs.get(db, 'stations', existing['station'])
    if identity.get('state') == 'deleted':
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'backend_changes', operation, {**existing, 'state': 'superseded', 'error': 'identity deleted'})
        return identity
    if station is None:
        err = ValueError('unknown station: ' + str(existing['station']))
        await _rollback_backend_change(service, existing, err, stopped=False)
        raise err
    if existing['backend'] not in backends:
        err = ValueError('unknown backend')
        await _rollback_backend_change(service, existing, err, stopped=False)
        raise err
    try:
        grants.validate_station_config(station, [ident], service['config'])
        prepared_binding = (station_binding(service, station, instance, event_context.identity_knowledge(service['root'], identity), lineage=[ident])
                            if existing.get('station_explicit', True) and not existing.get('runtime_binding') else None)
    except Exception as error:
        if _is_permanent_rejection(error):
            await _rollback_backend_change(service, existing, error, stopped=False)
        else:
            _record_backend_change_error(service, operation, error)
        raise
    binding_body = existing.get('runtime_binding')
    if binding_body is None:
        binding_body = {'id': 'binding_' + dbs.digest([str(service['root']), instance, operation])[:32], 'backend': existing['backend']}
        if prepared_binding is not None:
            binding_body['station'] = prepared_binding
        with dbs.transaction(service['root']) as db:
            change = dbs.require(db, 'backend_changes', operation)
            binding_body = change.setdefault('runtime_binding', binding_body)
            dbs.put(db, 'backend_changes', operation, change)
    try:
        await execution_state.control(service,instance,'stop',operation+'.stop',runtime)
    except Exception as error:
        if _is_permanent_rejection(error):
            await _rollback_backend_change(service, existing, error, stopped=False)
        else:
            _record_backend_change_error(service, operation, error)
        raise
    try:
        await runtime(service, 'instances/' + instance + '/binding', binding_body)
    except Exception as error:
        if _is_permanent_rejection(error):
            await _rollback_backend_change(service, existing, error, stopped=True)
        else:
            _record_backend_change_error(service, operation, error)
        raise
    with dbs.transaction(service['root']) as db:
        current_identity = dbs.require(db, 'identities', ident)
        desired_state = existing.get('previous_state', 'active')
        if current_identity.get('state') in ('deleted', 'paused', 'stopped'):
            desired_state = current_identity['state']
        restore_action = {'active': 'resume', 'paused': 'pause'}.get(desired_state)
        if restore_action is not None:
            execution_state.stage_control(db,service,instance,restore_action,operation+'.'+restore_action)
    if restore_action is not None:
        try:
            await execution_state.control(service,instance,restore_action,operation+'.'+restore_action,runtime)
        except Exception as error:
            _record_backend_change_error(service, operation, error)
            raise
    folder = event_context.identity_directory(service['root'], identity)
    config_path = folder / 'agent.json'
    if config_path.exists():
        config = json.loads(config_path.read_text())
        config['backend'] = existing['backend']
        config['station'] = station['id']
        event_context.atomic(config_path, json.dumps(config, indent=2) + '\n')
    with dbs.transaction(service['root']) as db:
        identity = dbs.require(db, 'identities', ident)
        final_state = identity['state'] if identity.get('state') in ('deleted', 'paused', 'stopped') else desired_state
        identity = spawning.normalize_providers(identity)
        identity.update(backend=existing['backend'], backend_location=backends[existing['backend']]['location'],
                        station=station['id'], state=final_state)
        identity.pop('runtime_config_error', None)
        identity['definition']['backend'] = existing['backend']
        identity['definition']['station'] = station['id']
        dbs.put(db, 'identities', ident, identity)
        receipt = {**existing, 'state': 'applied'}
        receipt.pop('error', None)
        dbs.put(db, 'backend_changes', operation, receipt)
    return identity


async def reconcile_backend_changes(service):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        pending = [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM objects WHERE kind='backend_changes' AND json_extract(body,'$.state')='applying'")]
    if not pending:
        return
    try:
        backends = await runtime(service, 'backends')
    except Exception as error:
        for change in pending:
            _record_backend_change_error(service, change['id'], error)
        return
    for change in pending:
        try:
            await _apply_backend_change(service, change, backends)
        except Exception:
            pass  # error is visibly recorded on backend_changes; transient failures retry on next tick


async def sync_runtime_metadata(service, *, start_push=None):
    try:
        backends = await runtime(service, 'backends')
        with dbs.transaction(service['root']) as db:
            for identity in dbs.objects(db, 'identities'):
                station = dbs.get(db, 'stations', identity['station'])
                backend_info = backends.get(identity['backend'])
                if station is None or backend_info is None:
                    missing = 'station' if station is None else 'backend'
                    identity['runtime_config_error'] = f'configured {missing} is unavailable: ' + str(identity[missing])
                    dbs.put(db, 'identities', identity['id'], identity)
                    continue
                identity = spawning.normalize_providers(identity)
                identity.update(backend_location=backend_info['location'])
                identity.pop('runtime_config_error', None)
                dbs.put(db, 'identities', identity['id'], identity)
        caps = await runtime(service, 'capabilities')
        service['push_enabled'] = 1 in caps.get('lifecycle_push_versions', []) and service['config'].get('runtime_push', True)
        service['runtime_synced'] = True
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'service_status', 'runtime_sync', {'ok': True, 'at': time.time()})
        if service['push_enabled'] and start_push is not None and not service.get('push_task'):
            start_push()
    except Exception as error:
        service['runtime_synced'] = False
        service.setdefault('push_enabled', False)
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'service_status', 'runtime_sync', {'ok': False, 'error': str(error), 'at': time.time()})


def _idempotent_job_event(folder, request_id, identity, text, events, created_at):
    event_path = folder / 'events' / (request_id + '.json')
    if event_path.exists():
        try:
            existing = json.loads(event_path.read_text())
            if (isinstance(existing, dict) and existing.get('id') == request_id
                    and existing.get('publisher') == identity
                    and existing.get('payload') == {'text': text}):
                return existing
        except (OSError, ValueError):
            pass
    return {
        'id': request_id,
        'seq': max((item['seq'] for item in events), default=0) + 1,
        'at': created_at,
        'stream': 'agent.jobs',
        'type': 'job.requested',
        'publisher': identity,
        'payload': {'text': text},
    }


def job_binding(service, record):
    ident = record['id']
    options = record['options']
    folder = service['root'] / 'ephemera' / record.get('origin', ident)
    job_station = dict(options['station'])
    binding = station_binding(service, job_station, ident, folder / '.knowledge', lineage=[record['parent']])
    # This fixed-leaf release belongs to the persistent owner, not to a station
    # template, the immediate parent job, or per-spawn arguments.
    binding.pop('released_owner_orientation', None)
    if (record['parent'] != '__interactive__' and not binding.get('sandbox')
            and 'knowledgetrees' in binding.get('mcp', {})):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            owner = dbs.require(db, 'identities', record['parent'])
        owner_dir = event_context.identity_directory(service['root'], owner)
        config_path = owner_dir / 'agent.json'
        if config_path.is_file() and json.loads(config_path.read_text()).get('release_orientation_to_children') is True:
            binding['released_owner_orientation'] = str(owner_dir)
    if record.get('parent_knowledge', 'none') == 'none' and 'knowledgetrees' in binding.get('mcp', {}):
        registry = Path(binding['mcp']['knowledgetrees']['environment']['KT_CONFIG'])
        roots = json.loads(registry.read_text())
        if roots['roots'].pop('parent', None) is not None:
            temporary = registry.with_suffix('.tmp')
            temporary.write_text(json.dumps(roots)+'\n')
            temporary.chmod(0o600)
            temporary.replace(registry)
    if record.get('parent_knowledge', 'none') != 'none' and 'knowledgetrees' in binding.get('mcp', {}):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            owner = None if record['parent'] == '__interactive__' else dbs.require(db, 'identities', record['parent'])
        parent_tree = parentage.directory(service['root'], record, owner) / '.knowledge'
        environment = binding['mcp']['knowledgetrees']['environment']
        registry = Path(environment['KT_CONFIG'])
        roots = json.loads(registry.read_text())
        roots['roots']['parent'] = {'path': str(parent_tree.resolve()), 'access': 'allow'}
        temporary = registry.with_suffix('.tmp')
        temporary.write_text(json.dumps(roots)+'\n')
        temporary.chmod(0o600)
        temporary.replace(registry)
        binding['knowledge_read'] = [*binding.get('knowledge_read', []), str(parent_tree)]
        if record['parent_knowledge'] == 'read_write':
            binding['knowledge_write'] = [*binding.get('knowledge_write', []), str(parent_tree)]
    for field in ('knowledge_read','knowledge_write'):
        binding[field]=list(dict.fromkeys([*binding.get(field,[]),str(folder)]))
    grants.validate_station_config(binding,[record['parent']],service.get('config',{}))
    return binding


async def _admit_ephemeral(service, ident, *, fail_on_hold=True):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        record = dbs.require(db, 'ephemera', ident)
        parent, stations, _ = parentage.resolve(db, record['parent'], record.get('parent_job'))
    if record.get('admission') == 'accepted':
        return execution_state.job_view(record, await execution_state.snapshot(service, ident, runtime))
    if record.get('admission') == 'cancelled':
        return None
    if parent['state'] in ('stopped', 'deleted'):
        if record.get('instance_created'):
            with contextlib.suppress(Exception):
                await execution_state.control(service,ident,'stop','admission:'+ident+':stop',runtime)
        with dbs.transaction(service['root']) as db:
            current = dbs.require(db, 'ephemera', ident)
            current.update(admission='cancelled', state='cancelled')
            current.pop('held', None)
            dbs.put(db, 'ephemera', ident, current)
            db.execute("DELETE FROM objects WHERE kind='job_observation_errors' AND id=?", (ident,))
        if fail_on_hold:
            raise ValueError('parent is ' + parent['state'] + '; job cancelled before admission')
        return None
    with contextlib.closing(dbs.reader(service['root'])) as db:
        hereditary_holds = _active_hereditary_holds(db, record['parent'], record.get('parent_job'))
    if (parent['state'] != 'active' and not ((record.get('parent_job') or record.get('revival_request')) and parent['state'] == 'paused')) or hereditary_holds:
        if record.get('instance_created') and not record.get('held'):
            with contextlib.suppress(Exception):
                await execution_state.control(service,ident,'pause','admission:'+ident+':pause',runtime)
        with dbs.transaction(service['root']) as db:
            current = dbs.require(db, 'ephemera', ident)
            current['held'] = True
            if hereditary_holds:
                existing_holds = list(current.get('inherited_holds') or [])
                for hk in hereditary_holds:
                    if hk not in existing_holds:
                        existing_holds.append(hk)
                current['inherited_holds'] = existing_holds
            dbs.put(db, 'ephemera', ident, current)
        if fail_on_hold:
            raise ValueError('parent hold retained before job admission')
        return None
    try:
        observed=await execution_state.snapshot(service,ident,runtime)
    except ValueError as error:
        if not str(error).startswith('HTTP 404'):raise
        observed=None
    if observed is not None:
        if any(request['id']==record['request'] for request in observed['requests']):
            with dbs.transaction(service['root']) as db:
                record=dbs.require(db,'ephemera',ident);record['admission']='accepted'
                dbs.put(db,'ephemera',ident,record)
            return execution_state.job_view(record,observed)
        if observed['phase'] in TERMINAL_JOB_PHASES or observed['phase']=='exhausted':
            with dbs.transaction(service['root']) as db:
                record=dbs.require(db,'ephemera',ident);record['admission']='cancelled'
                dbs.put(db,'ephemera',ident,record)
            return execution_state.job_view(record,observed)
    options=record['options']
    if observed is None and not record.get('instance_created'):
        backends=await runtime(service,'backends')
        if options['backend'] not in backends and not record.get('backend_explicit'):
            options=spawning.resolve(service['config'],parent,stations,station_id=record['station'] if record.get('station_explicit') else None,
                backends=backends,configuration=record.get('raw_configuration'))
            with dbs.transaction(service['root']) as db:
                record=dbs.require(db,'ephemera',ident)
                record.update(options=options,backend=options['backend'],backend_location=options['backend_location'],
                    compaction=options['compaction'],station=options['station']['id'])
                dbs.put(db,'ephemera',ident,record)
    if not isinstance(record.get('input'), dict):
        raise ValueError('ephemeral job has no durable input payload to admit')
    # Runtime input IDs are global, whereas the execution handle already carries
    # the controller namespace. Older receipts omitted that namespace. Status
    # above proves their input is not accepted by this execution before rekeying.
    scoped_request = 'job_' + dbs.digest([ident, 'initial'])[:32]
    if record['request'] != scoped_request:
        with dbs.transaction(service['root']) as db:
            record = dbs.require(db, 'ephemera', ident)
            record['input'] = {**record['input'], 'id': scoped_request}
            record['request'] = scoped_request
            dbs.put(db, 'ephemera', ident, record)
    job_request = record.get('input')
    if observed is None:
        binding = job_binding(service, record)
        session_title = (
            f"{record['name']} — {record['title']}"
            if record.get('name') and record.get('title')
            else (record.get('title') or record.get('name'))
        )
        await runtime(service, 'instances', {
            'id': ident,
            'backend': record['backend'],
            'backend_fallbacks': options.get('backend_fallbacks', []),
            'station': binding,
            'lifetime': 'job',
            **({'title': session_title} if session_title else {}),
            **({'completion':record['completion']} if record.get('completion') else {}),
            **({'history':record['history']} if record.get('history') else {}),
            'compaction': record['compaction'],
            'priority': options['priority'],
            **({'local_agent_exempt': options['local_agent_exempt']} if 'local_agent_exempt' in options else {}),
        })
    with dbs.transaction(service['root']) as db:
        current = dbs.require(db, 'ephemera', ident)
        current['instance_created'] = True
        current.pop('history', None)
        dbs.put(db, 'ephemera', ident, current)
        record = current
    with contextlib.closing(dbs.reader(service['root'])) as db:
        current_parent, _, _ = parentage.resolve(db, record['parent'], record.get('parent_job'))
        hereditary_holds = _active_hereditary_holds(db, record['parent'], record.get('parent_job'))
    if (current_parent['state'] != 'active' and not ((record.get('parent_job') or record.get('revival_request')) and current_parent['state'] == 'paused')) or hereditary_holds:
        with contextlib.suppress(Exception):
            await execution_state.control(service,ident,'pause','admission:'+ident+':pause',runtime)
        with dbs.transaction(service['root']) as db:
            current = dbs.require(db, 'ephemera', ident)
            current['held'] = True
            if hereditary_holds:
                existing_holds = list(current.get('inherited_holds') or [])
                for hk in hereditary_holds:
                    if hk not in existing_holds:
                        existing_holds.append(hk)
                current['inherited_holds'] = existing_holds
            dbs.put(db, 'ephemera', ident, current)
        if fail_on_hold:
            raise ValueError('parent hold retained before job admission')
        return None
    if record.get('held'):
        await execution_state.control(service,ident,'resume','admission:'+ident+':resume',runtime)
        with dbs.transaction(service['root']) as db:
            current = dbs.require(db, 'ephemera', ident)
            current.pop('held', None)
            dbs.put(db, 'ephemera', ident, current)
            record = current
    if record.get('start_waiting'):
        await execution_state.control(service,ident,'wait','admission:'+ident+':wait',runtime)
    else:
        await runtime(service, 'instances/' + ident + '/inputs', {**job_request, 'mode': 'inject'})
    with dbs.transaction(service['root']) as db:
        current = dbs.require(db, 'ephemera', ident)
        current['admission'] = 'accepted'
        current['instance_created'] = True
        current.pop('held', None)
        dbs.put(db, 'ephemera', ident, current)
        job_lifecycle.ensure(db, current)
        lifecycle.ensure_subscriptions(db)
        db.execute("DELETE FROM objects WHERE kind='job_observation_errors' AND id=?", (ident,))
        record = current
    _router(service).notify({}, deliveries_created=False)
    return execution_state.job_view(record, await execution_state.snapshot(service, ident, runtime))


async def reconcile_creating_ephemera(service):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        creating = [row['id'] for row in db.execute(
            "SELECT id FROM objects WHERE kind='ephemera' AND json_extract(body, '$.admission')='creating'"
        )]
    for ident in creating:
        lock = service.setdefault('spawn_locks', {}).setdefault(ident, asyncio.Lock())
        async with lock:
            try:
                await _admit_ephemeral(service, ident, fail_on_hold=False)
            except Exception as error:
                with dbs.transaction(service['root']) as db:
                    dbs.put(db, 'job_observation_errors', ident, {'execution': ident, 'error': str(error)})


def _descendant_ephemera(db, *, identity_id=None, job_origin=None):
    """Return current non-external ephemera strictly inside the target's lineage (BFS)."""
    if identity_id is not None:
        rows = db.execute(
            "SELECT body FROM objects WHERE kind='ephemera' "
            "AND json_extract(body, '$.parent') = ? "
            "AND json_extract(body, '$.superseded_by') IS NULL "
            "AND COALESCE(json_extract(body, '$.driver'), '') != 'external'",
            (identity_id,),
        )
        return [json.loads(row['body']) for row in rows]
    if job_origin is None:
        return []
    origin_by_id = {}
    current_edges = []
    for row in db.execute(
        "SELECT id, COALESCE(json_extract(body, '$.origin'), id) AS origin, "
        "json_extract(body, '$.parent_job') AS parent_job, "
        "json_extract(body, '$.superseded_by') AS superseded_by, "
        "COALESCE(json_extract(body, '$.driver'), '') AS driver "
        "FROM objects WHERE kind='ephemera'"
    ):
        origin_by_id[row['id']] = row['origin']
        if row['superseded_by'] is None and row['driver'] != 'external' and row['parent_job'] is not None:
            current_edges.append((row['id'], row['origin'], row['parent_job']))
    children_by_parent = {}
    for cid, origin, pj in current_edges:
        po = origin_by_id.get(pj, pj)
        children_by_parent.setdefault(po, []).append((cid, origin))
    matched_ids = []
    seen = {job_origin}
    queue = [job_origin]
    while queue:
        cur = queue.pop(0)
        for cid, origin in children_by_parent.get(cur, ()):
            if origin in seen:
                continue
            seen.add(origin)
            matched_ids.append(cid)
            queue.append(origin)
    out = []
    for cid in matched_ids:
        rec = dbs.get(db, 'ephemera', cid)
        if rec is not None:
            out.append(rec)
    return out


def _active_hereditary_holds(db, identity_id, parent_job=None):
    """Return active hereditary-pause source keys governing this lineage."""
    holds = []
    if identity_id and identity_id != '__interactive__':
        ident = dbs.get(db, 'identities', identity_id)
        if ident and ident.get('state') == 'paused' and ident.get('hereditary_pause'):
            holds.append('identity:' + identity_id)
    seen = set()
    cur_id = parent_job
    while cur_id and cur_id not in seen:
        seen.add(cur_id)
        rec = dbs.get(db, 'ephemera', cur_id)
        if not rec:
            break
        cur = lifecycle.current_job(db, rec)
        origin = cur.get('origin', cur['id'])
        if cur.get('hereditary_pause'):
            holds.append('job:' + origin)
        cur_id = cur.get('parent_job')
    return holds


async def _cascade_pause_descendants(service, source_key, operation, actor_identity, *, identity_id=None, job_origin=None):
    """Pause active descendants under a hereditary hold without claiming pre-existing independent holds."""
    with contextlib.closing(dbs.reader(service['root'])) as db:
        descendants = _descendant_ephemera(db, identity_id=identity_id, job_origin=job_origin)
    affected = []
    for child in descendants:
        cid = child['id']
        if child.get('state') in TERMINAL_JOB_PHASES or child.get('state') == 'deleted':
            continue
        if child.get('admission') != 'accepted':
            with dbs.transaction(service['root']) as db:
                rec = dbs.get(db, 'ephemera', cid)
                if rec and rec.get('admission') != 'cancelled' and rec.get('state') not in ('stopped', 'deleted'):
                    existing_holds = list(rec.get('inherited_holds') or [])
                    if not (rec.get('held') and not existing_holds):
                        if source_key not in existing_holds:
                            existing_holds.append(source_key)
                        rec['inherited_holds'] = existing_holds
                        rec['held'] = True
                        dbs.put(db, 'ephemera', cid, rec)
                        affected.append(cid)
            if child.get('instance_created'):
                with contextlib.suppress(Exception):
                    await execution_state.control(service, cid, 'pause', f'{operation}:cascade:{cid}', runtime, actor_identity)
            continue
        try:
            observed = await execution_state.snapshot(service, cid, runtime)
        except Exception:
            continue
        phase = execution_state.job_view(child, observed)['state']
        if phase in TERMINAL_JOB_PHASES or phase in ('stopped', 'deleted'):
            continue
        with dbs.transaction(service['root']) as db:
            rec = dbs.get(db, 'ephemera', cid)
            if not rec:
                continue
            existing_holds = list(rec.get('inherited_holds') or [])
            # Preserve pre-existing independent pause holds: do not claim them.
            if phase == 'paused' and not existing_holds:
                continue
            if source_key not in existing_holds:
                existing_holds.append(source_key)
            rec['inherited_holds'] = existing_holds
            dbs.put(db, 'ephemera', cid, rec)
        await execution_state.control(service, cid, 'pause', f'{operation}:cascade:{cid}', runtime, actor_identity)
        with dbs.transaction(service['root']) as db:
            rec = dbs.get(db, 'ephemera', cid)
            if rec:
                rec['state'] = 'paused'
                dbs.put(db, 'ephemera', cid, rec)
        affected.append(cid)
    return affected


async def _cascade_resume_descendants(service, source_key, operation, actor_identity, *, identity_id=None, job_origin=None):
    """Release only descendants paused by source_key once no other inherited hold remains."""
    with contextlib.closing(dbs.reader(service['root'])) as db:
        descendants = _descendant_ephemera(db, identity_id=identity_id, job_origin=job_origin)
    resumed = []
    for child in descendants:
        cid = child['id']
        if source_key not in (child.get('inherited_holds') or ()):
            continue
        with dbs.transaction(service['root']) as db:
            rec = dbs.get(db, 'ephemera', cid)
            if not rec:
                continue
            remaining = [h for h in (rec.get('inherited_holds') or ()) if h != source_key]
            if remaining:
                rec['inherited_holds'] = remaining
            else:
                rec.pop('inherited_holds', None)
            dbs.put(db, 'ephemera', cid, rec)
            unadmitted = rec.get('admission') != 'accepted'
        if remaining:
            continue
        if unadmitted:
            with contextlib.suppress(Exception):
                await _admit_ephemeral(service, cid, fail_on_hold=False)
            resumed.append(cid)
            continue
        try:
            observed = await execution_state.snapshot(service, cid, runtime)
        except Exception:
            continue
        phase = execution_state.job_view(child, observed)['state']
        if phase != 'paused':
            continue
        new_obs = await execution_state.control(service, cid, 'resume', f'{operation}:cascade:{cid}', runtime, actor_identity)
        new_state = (new_obs.get('phase') if isinstance(new_obs, dict) else None) or 'active'
        with dbs.transaction(service['root']) as db:
            rec = dbs.get(db, 'ephemera', cid)
            if rec:
                rec['state'] = new_state
                dbs.put(db, 'ephemera', cid, rec)
        _clear_delivery_backoff(service, execution={cid, *([child['origin']] if child.get('origin') else [])})
        resumed.append(cid)
    if resumed and service.get('wake') is not None:
        service['wake'].set()
    return resumed


def _cleanup_deleted_identity(service, db, identity):
    """Remove active operational traces of a deleted persistent identity while retaining its tombstone."""
    ident = identity['id']
    sched_stream = 'agent.schedule.' + ident
    sched_stream_prefix = sched_stream + '.'
    sched_source_prefix = 'schedule.' + ident + '.'
    removed = {
        'subscriptions': [],
        'sources': [],
        'streams': [],
        'actors': [],
        'stations': [],
        'backend_policies': [],
        'context_control': [],
        'obligations': [],
        'task_watches': [],
        'scheduled_ephemera': [],
        'telegram_reply_state': 0,
        'deliveries_cancelled': 0,
        'public_contacts_updated': [],
        'directory_removed': None,
    }

    # 1. Remove subscriptions targeting this identity and cancel its pending deliveries.
    sub_ids = []
    for sub in dbs.objects(db, 'subscriptions'):
        sid = sub.get('id', '')
        if (
            sub.get('target') == ident
            or sid in ('messages.' + ident, 'exhaustion.' + ident, 'jobs.' + ident, sched_stream)
            or sid.startswith(sched_stream_prefix)
        ):
            sub_ids.append(sid)
    for sid in sub_ids:
        db.execute("DELETE FROM objects WHERE kind='subscriptions' AND id=?", (sid,))
    removed['subscriptions'] = sorted(sub_ids)

    cur = db.execute(
        "UPDATE deliveries SET status='cancelled', error='identity deleted' "
        "WHERE target=? AND status IN ('pending', 'admitting')",
        (ident,),
    )
    cancelled = cur.rowcount
    if sub_ids:
        placeholders = ','.join('?' * len(sub_ids))
        cur = db.execute(
            f"UPDATE deliveries SET status='cancelled', error='identity deleted' "
            f"WHERE subscription IN ({placeholders}) AND status IN ('pending', 'admitting')",
            tuple(sub_ids),
        )
        cancelled += cur.rowcount
    removed['deliveries_cancelled'] = cancelled

    # 2. Remove sources owned by this identity along with their cursors and status.
    source_ids = []
    for src in dbs.objects(db, 'sources'):
        sid = src.get('id', '')
        if src.get('owner') == ident or sid.startswith(sched_source_prefix):
            source_ids.append(sid)
    for sid in source_ids:
        db.execute("DELETE FROM objects WHERE kind IN ('sources', 'cursors', 'source_status') AND id=?", (sid,))
    removed['sources'] = sorted(source_ids)

    # 3. Remove identity from public_contacts and drop unreferenced identity-owned streams.
    remaining_subs = dbs.objects(db, 'subscriptions')
    active_streams = {sub.get('stream') for sub in remaining_subs if sub.get('enabled', True)}
    for st in dbs.objects(db, 'streams'):
        sid = st.get('id', '')
        contacts = st.get('public_contacts')
        if isinstance(contacts, list) and ident in contacts:
            st['public_contacts'] = [c for c in contacts if c != ident]
            dbs.put(db, 'streams', sid, st)
            removed['public_contacts_updated'].append(sid)
        is_owned = st.get('owner') == ident or sid == sched_stream or sid.startswith(sched_stream_prefix)
        if is_owned and sid not in active_streams:
            db.execute("DELETE FROM objects WHERE kind='streams' AND id=?", (sid,))
            removed['streams'].append(sid)
    removed['streams'].sort()
    removed['public_contacts_updated'].sort()

    # 4. Remove backend policy, non-ephemeral actors, context_control, obligations, watches, scheduled_ephemera, telegram_reply_state.
    if dbs.get(db, 'backend_policies', ident) is not None:
        db.execute("DELETE FROM objects WHERE kind='backend_policies' AND id=?", (ident,))
        removed['backend_policies'].append(ident)

    for act in dbs.objects(db, 'actors'):
        if act.get('identity') == ident and not act.get('ephemeral'):
            aid = act.get('id')
            if aid:
                db.execute("DELETE FROM objects WHERE kind='actors' AND id=?", (aid,))
                removed['actors'].append(aid)
    if identity.get('instance') and identity['instance'] not in removed['actors']:
        inst_actor = dbs.get(db, 'actors', identity['instance'])
        if inst_actor and inst_actor.get('identity') == ident and not inst_actor.get('ephemeral'):
            db.execute("DELETE FROM objects WHERE kind='actors' AND id=?", (identity['instance'],))
            removed['actors'].append(identity['instance'])
    removed['actors'].sort()

    for cc in dbs.objects(db, 'context_control'):
        cid = cc.get('id', '')
        if cid == ident or cc.get('identity') == ident:
            db.execute("DELETE FROM objects WHERE kind='context_control' AND id=?", (cid,))
            removed['context_control'].append(cid)
    removed['context_control'].sort()

    for kind in ('obligations', 'task_watches', 'scheduled_ephemera'):
        for row in dbs.objects(db, kind):
            rid = row.get('id', '')
            if (
                row.get('identity') == ident
                or row.get('owner') == ident
                or row.get('parent') == ident
                or rid.startswith(f'obligation.{ident}.')
                or rid.startswith(f'watch.{ident}.')
            ):
                db.execute("DELETE FROM objects WHERE kind=? AND id=?", (kind, rid))
                removed[kind].append(rid)
        removed[kind].sort()

    cur = db.execute(
        "DELETE FROM objects WHERE kind=? AND instr(id,?)=1",
        (reply_tracking.KIND, ident + ':'),
    )
    removed['telegram_reply_state'] = cur.rowcount

    # 5. Remove dedicated station named after the identity if unused by any other non-deleted identity or active job.
    if dbs.get(db, 'stations', ident) is not None:
        other_identity_uses = any(
            row.get('id') != ident and row.get('state') != 'deleted' and row.get('station') == ident
            for row in dbs.objects(db, 'identities')
        )
        active_job_uses = any(
            row.get('state') not in TERMINAL_JOB_PHASES and row.get('station') == ident
            for row in dbs.objects(db, 'ephemera')
        )
        if not other_identity_uses and not active_job_uses:
            db.execute("DELETE FROM objects WHERE kind='stations' AND id=?", (ident,))
            removed['stations'].append(ident)

    # 6. Remove the managed identity directory under root/identities/<id> (never an external path)
    #    unless a live identity still resolves to that same folder through its own binding.
    identities_root = (service['root'] / 'identities').resolve()
    managed_dir = identities_root / ident
    shared = any(
        row.get('id') != ident
        and row.get('state') != 'deleted'
        and event_context.identity_directory(service['root'], row).resolve().is_relative_to(managed_dir)
        for row in dbs.objects(db, 'identities')
    )
    if managed_dir.is_symlink():
        managed_dir.unlink()
    elif not shared and managed_dir.parent == identities_root and managed_dir.exists():
        shutil.rmtree(managed_dir)
        removed['directory_removed'] = str(managed_dir)

    return removed


async def control_identity(service, ident, action, operation=None, *, hereditary=False):
    if isinstance(action, str) and action.strip().lower() in ('pause', 'resume', 'stop', 'delete'):
        action = action.strip().lower()
    if action not in ('pause', 'resume', 'stop', 'delete'):
        raise ValueError('unknown identity action')
    if hereditary and action != 'pause':
        raise ValueError('hereditary is only supported for pause')
    operation = operation or dbs.identifier('control')
    with dbs.transaction(service['root']) as db:
        identity = dbs.require(db, 'identities', ident)
        old = dbs.get(db, 'control_intents', operation)
        if old:
            if old.get('identity') != identity['id'] or old['action'] != action or bool(old.get('hereditary')) != bool(hereditary):
                raise ValueError('control operation reused with different command')
            intent = old
        else:
            if identity['state'] == 'deleted' and action != 'delete':
                raise ValueError('deleted identity cannot be resumed')
            intent = execution_state.stage_control(db, service, identity['instance'], action, operation, identity['id'])
            if hereditary:
                intent['hereditary'] = True
                dbs.put(db, 'control_intents', operation, intent)
            identity['state'] = {'pause': 'paused', 'resume': 'active', 'stop': 'stopped', 'delete': 'deleted'}[action]
            if action == 'pause' and hereditary:
                identity['hereditary_pause'] = True
            elif action in ('resume', 'stop', 'delete'):
                identity.pop('hereditary_pause', None)
            dbs.put(db, 'identities', identity['id'], identity)
    observed = await execution_state.control(service, intent['execution'], action, operation, runtime, identity['id'])
    cascaded = []
    cleanup = None
    source_key = 'identity:' + identity['id']
    if action == 'pause' and hereditary:
        cascaded = await _cascade_pause_descendants(service, source_key, operation, identity['id'], identity_id=identity['id'])
    elif action == 'resume':
        cascaded = await _cascade_resume_descendants(service, source_key, operation, identity['id'], identity_id=identity['id'])
        _clear_delivery_backoff(service, target=identity['id'], execution=identity['instance'])
        if service.get('wake') is not None:
            service['wake'].set()
    elif action == 'delete':
        with dbs.transaction(service['root']) as db:
            current_identity = dbs.require(db, 'identities', ident)
            cleanup = _cleanup_deleted_identity(service, db, current_identity)
        _clear_delivery_backoff(service, target=identity['id'], execution=identity['instance'])
        if cleanup and cleanup['sources']:
            _notify_sources(service)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        identity = dbs.require(db, 'identities', ident)
    return {
        **identity, 'desired_state': identity['state'], 'control': operation,
        'execution_status': observed,
        **({'hereditary': True, 'cascaded': cascaded} if hereditary else {}),
        **({'resumed_descendants': cascaded} if action == 'resume' and cascaded else {}),
        **({'cleanup': cleanup} if cleanup is not None else {}),
    }


async def _control_ephemeral_impl(service, job, action, operation, actor_identity, *, hereditary=False):
    if isinstance(action, str) and action.strip().lower() in ('pause', 'resume', 'stop', 'delete'):
        action = action.strip().lower()
    if action not in ('pause', 'resume', 'stop', 'delete'):
        raise ValueError('control_ephemeral action must be pause, resume, stop or delete')
    if hereditary and action != 'pause':
        raise ValueError('hereditary is only supported for pause')
    with contextlib.closing(dbs.reader(service['root'])) as db:
        current = lifecycle.current_job(db, job)
    if current.get('driver') == 'external':
        raise ValueError('external interactive sessions cannot be controlled via runtime')
    operation = operation or dbs.identifier('control')
    observed = await execution_state.control(service, current['id'], action, operation, runtime, actor_identity)
    new_state = (observed.get('phase') if isinstance(observed, dict) else None) or {
        'pause': 'paused', 'resume': 'active', 'stop': 'stopped', 'delete': 'deleted',
    }[action]
    origin = current.get('origin', current['id'])
    source_key = 'job:' + origin
    with dbs.transaction(service['root']) as db:
        rec = dbs.get(db, 'ephemera', current['id'])
        if rec is not None:
            rec['state'] = new_state
            # Direct control on this job establishes its own explicit hold/release,
            # clearing any inherited hold provenance so an ancestor's later resume
            # does not override an explicit pause/stop on this child.
            rec.pop('inherited_holds', None)
            if action == 'pause' and hereditary:
                rec['hereditary_pause'] = True
            elif action in ('resume', 'stop', 'delete'):
                rec.pop('hereditary_pause', None)
            dbs.put(db, 'ephemera', current['id'], rec)
            current = rec
    cascaded = []
    if action == 'pause' and hereditary:
        cascaded = await _cascade_pause_descendants(service, source_key, operation, actor_identity, job_origin=origin)
    elif action == 'resume':
        cascaded = await _cascade_resume_descendants(service, source_key, operation, actor_identity, job_origin=origin)
        _clear_delivery_backoff(service, execution={current['id'], job['id'], *([origin] if origin else [])})
        if service.get('wake') is not None:
            service['wake'].set()
    with contextlib.closing(dbs.reader(service['root'])) as db:
        current = dbs.get(db, 'ephemera', current['id']) or current
        controls = dbs.execution_controls(db, current['id'])
    from . import tool_views as _tool_views
    view = _tool_views.job(current, observed, requested=job['id'], controls=controls)
    if hereditary:
        view['hereditary'] = True
        view['cascaded'] = cascaded
    elif action == 'resume' and cascaded:
        view['resumed_descendants'] = cascaded
    return view


async def _reconcile_accepted_delivery(service, row_id, recipient, request_id):
    """Check canonical runtime state to reconcile a lost-ack delivery before retrying/failing."""
    observed = await execution_state.snapshot(service, recipient, runtime)
    if any(item.get('id') == request_id for item in observed['requests']):
        with dbs.transaction(service['root']) as db:
            db.execute("UPDATE deliveries SET status='accepted',error=NULL WHERE id=?", (row_id,))
            db.execute("UPDATE delivery_acks SET ack_execution=? WHERE delivery=?", (recipient, row_id))
        return True, observed
    return False, observed


def _delivery_backoff_ready(service, delivery_id, now):
    entry = service.get('delivery_backoff', {}).get(delivery_id)
    return entry is None or now >= entry['next_at']


def _record_delivery_failure(service, delivery_id, now, *, held=False, target=None, execution=None):
    backoff = service.setdefault('delivery_backoff', {})
    count = backoff.get(delivery_id, {}).get('failures', 0) + 1
    base = max(0.1, min(float(service.get('config', {}).get('poll_seconds', 0.25)), 1.0))
    cap = 60.0 if held else 5.0
    delay = min(base * (2 ** min(count - 1, 8)), cap)
    entry = {'failures': count, 'next_at': now + delay}
    if target is not None:
        entry['target'] = target
    if execution is not None:
        entry['execution'] = execution
    backoff[delivery_id] = entry


def _clear_delivery_backoff(service, delivery_id=None, *, target=None, execution=None):
    backoff = service.get('delivery_backoff')
    if not backoff:
        return
    if delivery_id is not None:
        backoff.pop(delivery_id, None)
        return
    if target is None and execution is None:
        backoff.clear()
        return
    executions = {execution} if isinstance(execution, str) else set(execution or ())
    for key in list(backoff):
        entry = backoff[key]
        entry_target = entry.get('target')
        entry_execution = entry.get('execution')
        if entry_target is None and entry_execution is None:
            backoff.pop(key, None)
        elif (target is not None and entry_target == target) or (entry_execution is not None and entry_execution in executions):
            backoff.pop(key, None)


def _clear_owner_delivery_backoff(service, owner):
    if not owner:
        return
    target = None
    executions = {owner}
    with contextlib.closing(dbs.reader(service['root'])) as db:
        actor = dbs.get(db, 'actors', owner)
        if actor and not actor.get('ephemeral'):
            target = actor.get('identity')
        elif actor:
            job = dbs.get(db, 'ephemera', owner)
            if job and job.get('origin'):
                executions.add(job['origin'])
    _clear_delivery_backoff(service, target=target, execution=executions)


def _delivery_idle_timeout(service, now):
    deadlines = [float(entry.get('next_at', 0))
                 for entry in (service.get('delivery_backoff') or {}).values()]
    if service.get('delivery_retry_at') is not None:
        deadlines.append(service['delivery_retry_at'])
    return max(0.1, min(60.0, min(deadlines) - now)) if deadlines else 60.0


def _positive_limit(value, default):
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value if value > 0 else default
    if isinstance(value, float) and value > 0:
        return int(value)
    return default


def _burst_window(service):
    value = (service.get('config') or {}).get('delivery_burst_window_seconds', 10.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 10.0
    return float(value) if value > 0 else 0.0


def _delivery_is_critical(subscription):
    """Runtime replacement bypasses pacing; model-facing observations do not."""
    return isinstance(subscription, dict) and subscription.get('action') == 'respawn'


def _delivery_pacing_target(row, subscription):
    """Synthetic owners route to independent executions, not one shared agent."""
    target = row.get('target')
    if target in ('__interactive__', '__standalone__') and subscription.get('execution'):
        return target + ':' + str(subscription['execution'])
    return str(target)


def _delivery_budget(service, row, now, subscription):
    """Return (ready, entries) for one target/subscription burst window."""
    window = _burst_window(service)
    if window <= 0:
        return True, []
    config = service.get('config') or {}
    limits = (
        ('target:' + _delivery_pacing_target(row, subscription), _positive_limit(config.get('delivery_burst_limit'), 8)),
        ('subscription:' + str(row.get('subscription')),
         _positive_limit(config.get('delivery_subscription_burst_limit'), 6)),
    )
    pacing = service.setdefault('delivery_pacing', {})
    entries = []
    ready = True
    for key, limit in limits:
        entry = pacing.get(key)
        if entry is None or now - entry.get('start', now) >= window:
            entry = {'start': now, 'count': 0}
            pacing[key] = entry
        entries.append(entry)
        if entry['count'] >= limit:
            ready = False
    return ready, entries


def _fair_delivery_order(rows, subs):
    """Interleave ordinary deliveries by target so one flooded target cannot starve others."""
    critical = []
    groups = {}
    for row in rows:
        subscription = subs.get(row['subscription']) or {}
        if _delivery_is_critical(subscription):
            critical.append(row)
        else:
            groups.setdefault(_delivery_pacing_target(row, subscription), []).append(row)
    queues = [list(queue) for queue in groups.values()]
    ordered = []
    while queues:
        for queue in list(queues):
            ordered.append(queue.pop(0))
            if not queue:
                queues.remove(queue)
    return critical + ordered


def _pending_deliveries(db, exclude=None):
    rows = [dict(row) for row in db.execute(
        "SELECT d.*, COALESCE(a.replay,0) AS replay FROM deliveries d "
        "LEFT JOIN delivery_acks a ON a.delivery=d.id "
        "WHERE d.status IN ('pending','uncertain') "
        "AND a.acked_at IS NULL "
        "ORDER BY d.rowid")]
    if exclude:
        rows = [row for row in rows if row['id'] not in exclude]
    if not rows:
        return [], {}
    sub_ids = sorted({row['subscription'] for row in rows if row.get('subscription')})
    subs = {}
    for start in range(0, len(sub_ids), 500):
        chunk = sub_ids[start:start + 500]
        placeholders = ','.join('?' for _ in chunk)
        for row in db.execute(
            f"SELECT body FROM objects WHERE kind='subscriptions' AND id IN ({placeholders})",
            chunk,
        ):
            item = json.loads(row['body'])
            subs[item['id']] = item
    sinks = {item['id']: item for item in dbs.objects(db, 'sinks')}
    def _eligible(row):
        sub = subs.get(row['subscription']) or {}
        sink_id = sub.get('sink')
        if sink_id:
            sink = sinks.get(sink_id)
            if sink is not None and not sink.get('enabled', True):
                return False
            return True
        return row['status'] == 'pending'
    rows=[row for row in rows if _eligible(row)]
    # Run respawn deliveries before ordinary deliveries so queued events waiting on an exhausted target converge in the same wake.
    rows.sort(key=lambda row: 0 if (subs.get(row['subscription']) or {}).get('action') == 'respawn' else 1)
    return rows, subs


async def _deliver_batch(service, rows, subs, *, respect_backoff=False):
    attempted = set()
    failed = set()
    respawn_succeeded = False
    now = time.monotonic()
    held_snapshots = {}
    previous_held_snapshots = service.get('_batch_held_snapshots')
    service['_batch_held_snapshots'] = held_snapshots
    previous_guard_cache = service.get('_batch_guard_cache')
    service['_batch_guard_cache'] = {}
    context_held_pairs = set()
    try:
        for row in _fair_delivery_order(rows, subs):
            if respect_backoff and not _delivery_backoff_ready(service, row['id'], now):
                continue
            subscription = subs.get(row['subscription']) or {}
            row_target = row.get('target')
            backoff_target = None if row_target in ('__interactive__', '__standalone__') else row_target
            backoff_execution = subscription.get('execution')
            budget = []
            if not _delivery_is_critical(subscription):
                ready, budget = _delivery_budget(service, row, now, subscription)
                if not ready:
                    # Leave the delivery pending; it is retried when the burst window
                    # reopens. Other targets keep flowing thanks to fair ordering.
                    retry_at = max(entry['start'] + _burst_window(service) for entry in budget)
                    service['delivery_retry_at'] = min(
                        service.get('delivery_retry_at', retry_at), retry_at)
                    continue
                for entry in budget:
                    entry['count'] += 1
            attempted.add(row['id'])
            try:
                outcome = await deliver(service, row)
                if outcome is CONTEXT_GUARD_HELD:
                    # The full payload stays queued, but the row now waits out a
                    # bounded held backoff instead of being re-evaluated every
                    # tick behind hundreds of other held rows.
                    for entry in budget:
                        entry['count'] -= 1
                    failed.add(row['id'])
                    _record_delivery_failure(
                        service, row['id'], time.monotonic(),
                        held=True, target=backoff_target, execution=backoff_execution,
                    )
                    if row.get('error') != 'context pressure; delivery retained':
                        context_held_pairs.add((row.get('target'), row.get('subscription')))
                    continue
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    result=db.execute('SELECT status FROM deliveries WHERE id=?',(row['id'],)).fetchone()
                if result and result['status']=='uncertain':
                    _record_delivery_failure(
                        service, row['id'], time.monotonic(),
                        target=backoff_target, execution=backoff_execution,
                    )
                    failed.add(row['id'])
                    continue
                _clear_delivery_backoff(service, row['id'])
                if (subs.get(row['subscription']) or {}).get('action') == 'respawn':
                    respawn_succeeded = True
                    # Wake only the replaced target's held deliveries. Clearing the
                    # whole map replays every unrelated held backlog.
                    _clear_delivery_backoff(service, target=backoff_target, execution=backoff_execution)
            except KeyError as error:
                failed.add(row['id'])
                _clear_delivery_backoff(service, row['id'])
                with dbs.transaction(service['root']) as db:
                    db.execute("UPDATE deliveries SET status='undeliverable',error=? WHERE id=?", (str(error), row['id']))
            except router_policy.ProviderDirectoryRestriction as error:
                # The provider policy rejects this station directory on every
                # attempt, so retrying keeps the row pending forever. Retained
                # conversation is unrecoverable here and the event remains on its
                # stream for a deliberate resend.
                failed.add(row['id'])
                _clear_delivery_backoff(service, row['id'])
                with dbs.transaction(service['root']) as db:
                    db.execute("UPDATE deliveries SET status='undeliverable',error=? WHERE id=?",
                               ('permanent provider-policy rejection: ' + str(error), row['id']))
            except Exception as error:
                held = isinstance(error, DeliveryHeld)
                if held:
                    # Held retries never reached admission. Keeping their slots would
                    # repeatedly starve later rows of this very subscription.
                    for entry in budget:
                        entry['count'] -= 1
                failed.add(row['id'])
                _record_delivery_failure(
                    service, row['id'], now if held else time.monotonic(),
                    held=held, target=backoff_target, execution=backoff_execution,
                )
                error_text = str(error)
                if held and row.get('status') == 'pending' and row.get('error') == error_text:
                    continue
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    current_row = db.execute('SELECT status, error FROM deliveries WHERE id=?', (row['id'],)).fetchone()
                if current_row is None or current_row['status'] == 'admitting' or current_row['error'] != error_text:
                    with dbs.transaction(service['root']) as db:
                        db.execute("UPDATE deliveries SET status=CASE WHEN status='admitting' THEN 'pending' ELSE status END,error=? WHERE id=?", (error_text, row['id']))
    finally:
        for target, subscription in context_held_pairs:
            # One write per held target/subscription replaces the stale error on
            # every retained row, instead of one transaction per delivery.
            with dbs.transaction(service['root']) as db:
                db.execute(
                    "UPDATE deliveries SET error=? WHERE target=? AND subscription=? AND status='pending'",
                    ('context pressure; delivery retained', target, subscription))
        if previous_held_snapshots is None:
            service.pop('_batch_held_snapshots', None)
        else:
            service['_batch_held_snapshots'] = previous_held_snapshots
        if previous_guard_cache is None:
            service.pop('_batch_guard_cache', None)
        else:
            service['_batch_guard_cache'] = previous_guard_cache
    return attempted, failed, respawn_succeeded


def _should_nudge_idle_ephemeral(service, ephemeral, observed, request, now):
    if ephemeral.get('completion') != 'explicit' or ephemeral.get('completion_nudge_sent'):
        return False
    if ephemeral.get('condition') or ephemeral.get('start_waiting'):
        return False
    if observed.get('phase') != 'idle':
        return False
    delay = service.get('config', {}).get('ephemeral_idle_nudge_seconds', 15.0)
    if delay is None:
        return False
    if not isinstance(request, dict) or request.get('state') != 'complete':
        return False
    completed_at = request.get('completed_at')
    if not isinstance(completed_at, (int, float)) or isinstance(completed_at, bool):
        return False
    return (now - float(completed_at)) >= float(delay)


async def _nudge_idle_ephemeral(service, ephemeral):
    parent_ref = ephemeral.get('parent_job') or ephemeral.get('parent') or 'your parent'
    nudge = {
        'id': 'complete_nudge_' + ephemeral['id'],
        'mode': 'inject',
        'text': (
            'Your turn ended idle without calling complete_job. '
            'Prose replies are not delivered to your parent (' + parent_ref + ') and do not finish this job. '
            'If your task is done, call tools.cointos.complete_job({result: "<your verified answer>"}) inside execute now.'
        ),
    }
    await runtime(service, 'instances/' + ephemeral['id'] + '/inputs', nudge)
    with dbs.transaction(service['root']) as db:
        current = dbs.get(db, 'ephemera', ephemeral['id'])
        if current is not None:
            current['completion_nudge_sent'] = True
            dbs.put(db, 'ephemera', current['id'], current)


async def _observe_jobs(service, owners, raise_on_observation_error):
    if owners is not None and not owners:
        return False
    # Look up observations and failures only for the jobs in this wake.
    query = """
        SELECT e.body, o.body AS observation, err.id AS failed,
               json_extract(e.body,'$.state') AS state
        FROM objects e
        LEFT JOIN objects o ON o.kind='job_lifecycle_observations' AND o.id=e.id
        LEFT JOIN objects err ON err.kind='job_observation_errors' AND err.id=e.id
        WHERE e.kind='ephemera' AND json_extract(e.body,'$.successor') IS NULL
        AND COALESCE(json_extract(e.body,'$.admission'),'') != 'refreshing'
        AND COALESCE(json_extract(e.body,'$.driver'),'') != 'external'"""
    args = list(owners or ())
    if args:
        query += ' AND e.id IN (' + ','.join('?' for _ in args) + ')'
    ephemera = []
    with contextlib.closing(dbs.reader(service['root'])) as db:
        for row in db.execute(query, args):
            prior = json.loads(row['observation']) if row['observation'] else None
            if (owners is None and row['state'] in TERMINAL_JOB_PHASES and not row['failed']
                    and prior and prior.get('phase') == row['state']):
                continue
            ephemera.append((json.loads(row['body']), prior, row['failed']))
    for ephemeral, prior, failed in ephemera:
        try:
            observed=await execution_state.snapshot(service,ephemeral['id'],runtime)
            request=next((item for item in observed['requests'] if item['id']==ephemeral['request']),None)
            phase=observed['phase']
            if _should_nudge_idle_ephemeral(service, ephemeral, observed, request, time.time()):
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    transition = dbs.get(db, 'context_controls', context_control.key(ephemeral, ephemeral['id']))
                if context_control.holds(transition, ephemeral['id']):
                    continue
                await _nudge_idle_ephemeral(service, ephemeral)
                continue
            if prior and prior['phase']==phase:
                if failed:
                    with dbs.transaction(service['root']) as db:db.execute("DELETE FROM objects WHERE kind='job_observation_errors' AND id=?",(ephemeral['id'],))
                continue
            final=[]
            if phase in TERMINAL_JOB_PHASES:
                if ephemeral.get('completion')=='explicit' and phase=='complete':
                    final=[{'type':'job.result','text':observed['instance'].get('result','')}]
                else:
                    outputs=await runtime(service,'instances/'+ephemeral['id']+'/events')
                    final=[item['data']['output'] for item in outputs if item.get('kind')=='output'
                        and item.get('data',{}).get('output',{}).get('type')=='session.result']
            with dbs.transaction(service['root']) as db:
                current=dbs.require(db,'ephemera',ephemeral['id'])
                current.update(state=phase,state_source='runtime',runtime_revision=observed['revision'])
                if phase in TERMINAL_JOB_PHASES:
                    req_list = observed.get('requests') if isinstance(observed.get('requests'), list) else []
                    compact_counts = {
                        label: sum(1 for item in req_list if isinstance(item, dict) and item.get('state') == key)
                        for label, key in (('queued', 'queued'), ('running', 'running'), ('completed', 'complete'), ('failed', 'failed'))
                    }
                    inst = observed.get('instance') if isinstance(observed.get('instance'), dict) else {}
                    compact_status = {
                        'phase': observed.get('phase'),
                        'revision': observed.get('revision'),
                        'instance': {k: inst[k] for k in ('id', 'state', 'exhausted', 'result', 'last_error', 'configuration_error') if k in inst},
                    }
                    compact_req = {k: request[k] for k in ('id', 'state', 'created_at', 'completed_at', 'error') if k in request} if isinstance(request, dict) else request
                    current['result'] = {
                        'request': compact_req,
                        'status': compact_status,
                        'input_counts': compact_counts,
                        'output': _compact_output(final[-1]) if final else None,
                    }
                dbs.put(db,'ephemera',current['id'],current)
                if phase!='exhausted':
                    job_lifecycle.publish(db,current,phase,publish_tx,{'runtime_revision':observed['revision'],
                        'runtime_phase':observed['phase'],'request':current['request']})
                dbs.put(db,'job_lifecycle_observations',current['id'],{'phase':phase,'revision':observed['revision']})
                if failed:
                    db.execute("DELETE FROM objects WHERE kind='job_observation_errors' AND id=?",(current['id'],))
                evaluation=dbs.get(db,'evaluations',current['id'])
                if phase in TERMINAL_JOB_PHASES:
                    # Shared job results remain available to explicit consumers; parent notification
                    # uses only its ordinary per-job lifecycle subscription.
                    if evaluation is None:
                        publish_tx(db,'agent.jobs','ephemeral.'+phase,
                            {'parent':current.get('parent_job',current['parent']),'execution':current['id'],'job':current.get('origin',current['id']),'result':current['result']},
                            'runtime','ephemeral-result:'+current['id']+':'+str(observed['revision']))
                    elif evaluation['outcome']=='pending':
                        evaluation.update(outcome='indeterminate',reason='evaluator ended without a report')
                        dbs.put(db,'evaluations',current['id'],evaluation)
                        db.execute('UPDATE deliveries SET status=? WHERE id=?',('indeterminate',evaluation['delivery']))
            _router(service).notify({}, deliveries_created=False)
        except Exception as error:
            with dbs.transaction(service['root']) as db:
                if not dbs.get(db, 'ephemera', ephemeral['id']):
                    continue
                dbs.put(db,'job_observation_errors',ephemeral['id'],{'execution':ephemeral['id'],'error':str(error)})
            if raise_on_observation_error:raise
            # Unavailable runtime state remains unknown, never guessed complete or alive.

    return bool(ephemera)


async def _drain_deliveries(service, respect_backoff, exclude=None):
    with contextlib.closing(dbs.reader(service['root'])) as db:
        pending, subscriptions = _pending_deliveries(db, exclude)
    attempted, _, _ = await _deliver_batch(service, pending, subscriptions, respect_backoff=respect_backoff)
    return attempted


async def tick(service, poll=True, reconcile_runtime=True, owners=None, *, respect_backoff=False, raise_on_observation_error=False):
    service.pop('delivery_retry_at', None)
    if service.get('runtime_synced') is False:
        await sync_runtime_metadata(service)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        has_admitting = db.execute("SELECT 1 FROM deliveries WHERE status='admitting' LIMIT 1").fetchone() is not None
    if has_admitting:
        with dbs.transaction(service['root']) as db:
            db.execute("UPDATE deliveries SET status='pending' WHERE status='admitting'")
    await reconcile_creating_identities(service)
    if not service.get('identity_scheduling_synced') and time.monotonic() >= service.get('identity_scheduling_retry_at', 0):
        await reconcile_identity_scheduling(service)
    await reconcile_backend_changes(service)
    await execution_state.reconcile_controls(service, runtime, respect_backoff=respect_backoff)
    await reconcile_creating_ephemera(service)
    if reconcile_runtime:
        try:
            await lifecycle.poll(service, runtime, publish_tx)
        except Exception as error:
            with dbs.transaction(service['root']) as db:
                dbs.put(db,'service_status','runtime_poll',{'ok':False,'error':str(error),'at':time.time()})
    if poll:
        await sources_tick(service)
    # Replay happens after runtime reconciliation so a context-exhaustion
    # replacement's new execution is already visible as the recipient.
    replay_unacked(service)
    reply_tracking.check_unhandled(service, publish)
    attempted = await _drain_deliveries(service, respect_backoff)
    ephemera = await _observe_jobs(service, owners, raise_on_observation_error)
    now_mono = time.monotonic()
    if now_mono - service.get('last_prune_at', 0.0) >= 60.0:
        service['last_prune_at'] = now_mono
        with contextlib.closing(dbs.reader(service['root'])) as db:
            completed = {row[0] for row in db.execute("SELECT id FROM objects WHERE kind='completed_inputs'")}
        await asyncio.to_thread(retention.prune,service,completed)

    # Without a delivery or observation there is no new work to drain.
    if not attempted and not ephemera:
        return
    # Deliver only newly created lifecycle notifications in this wake.
    await _drain_deliveries(service, respect_backoff, attempted)


async def _chat(request, service, parts, body, *, paired=False):
    if request.method == 'POST' and parts[2:] == ['dictate']:
        if not paired:
            if not dashboard_session.authorized(service, request):
                raise web.HTTPUnauthorized()
        if paired and 'live' in request.query:
            from . import hub_speech
            return await hub_speech.dictate(request, service.setdefault('hub_speech', {}))
        return await chat.dictate(request)
    if paired and request.method == 'GET' and parts[2:] == ['inbox']:
        page = await asyncio.to_thread(chat.inbox, service['root'], int(request.query['after']),
                                       int(request.query.get('since', 0)) / 1000)
        return web.json_response(page, headers=chat.HEADERS)
    if paired and request.method == 'POST' and parts[2:] == ['alarm_status']:
        seq = body.get('seq')
        status_val = body.get('status')
        if type(seq) is not int or seq <= 0 or status_val not in ('fired', 'failed'):
            raise ValueError('alarm_status requires integer seq and status fired|failed')
        err_text = str(body.get('error') or '').strip()
        key = f'alarm:{seq}'
        with dbs.transaction(service['root']) as db:
            rec = dbs.get(db, 'emergency_alarms', key) or {'id': key, 'seq': seq, 'sender': 'unknown', 'title': 'Emergency Alarm'}
            rec['status'] = status_val
            rec['updated_at'] = time.time()
            if err_text:
                rec['error'] = err_text
            dbs.put(db, 'emergency_alarms', key, rec)
        if status_val == 'failed':
            _alert_alarm_failure(service, seq, rec.get('sender', 'unknown'), rec.get('title', 'Emergency Alarm'),
                                 f'Android Hub reported alarm fire failure: {err_text or "unknown error"}')
        return web.json_response({'ok': True, 'seq': seq, 'status': status_val}, headers=chat.HEADERS)
    if paired and request.method == 'GET' and parts[2:] == ['status']:
        from . import hub_settings
        return web.json_response(await hub_settings.status(service, named(request.query['to'])), headers=chat.HEADERS)
    if paired and parts[2:] in (['settings'], ['scheduler']):
        from . import hub_settings
        return await hub_settings.handle(service, request, parts[2], body)
    if paired and request.method == 'GET' and parts[2:] == ['gauges']:
        return web.json_response(await dashboard.chat_metrics(service, with_rates=False), headers=chat.HEADERS)
    if paired and request.method == 'GET' and parts[2:] == ['rates']:
        return dashboard.chart_frames(service)
    if paired and request.method == 'GET' and parts[2:] == ['transcript']:
        return await chat.transcript(service, runtime, named(request.query['to']), request.query.get('before'),
                                     full=request.query.get('full') == '1')
    if paired and parts[2:] == ['authenticate']:
        from . import sudo_auth
        approvals = service.setdefault('sudo_approvals', sudo_auth.Approvals())
        return sudo_auth.decision(approvals, request, body, 'owner (Android Hub)')
    if parts[2:3] == ['attachments']:
        if request.method == 'POST' and len(parts) == 3:
            return await chat_media.upload(request, service)
        if request.method == 'GET' and len(parts) == 4:
            return await asyncio.to_thread(chat.download, service['root'], parts[3])
        raise web.HTTPNotFound()
    if request.method == 'GET':
        if len(parts) == 2:
            return chat.page()
        if len(parts) == 3 and parts[2] in chat.ASSETS:
            return chat.asset(parts[2])
        if parts[2:] in (['app', 'version'], ['app', 'download']):
            return await asyncio.to_thread(chat.hub_app, service['root'], parts[3])
        if parts[2:] == ['stream']:
            address = named(request.query['to']) if 'to' in request.query else None
            if paired:
                if not address:
                    raise web.HTTPBadRequest()
                return chat.frames(service, _router(service), address, include_roster=False, user_only=True)
            return await chat.stream(request, service, _router(service), address, user_only=True)
        if parts[2:] == ['agents']:
            return web.json_response(await asyncio.to_thread(chat.agents, service['root']), headers=chat.HEADERS)
        if parts[2:] == ['phases'] and not paired:
            return web.json_response(await chat.phases(service, runtime), headers=chat.HEADERS)
        if parts[2:] == ['metrics']:
            return web.json_response(await dashboard.chat_metrics(service), headers=chat.HEADERS)
        if parts[2:] == ['overview']:
            # The tailnet preview needs timing and execution labels only. Never
            # return the dashboard object, control grants or station metadata.
            view = await dashboard.snapshot(service, runtime)
            rows = view['identities']
            fields = ('id', 'actual_phase', 'desired_phase')
            schedule_fields = ('id', 'label', 'next_due', 'purpose', 'owner')
            if paired:
                rows = [*rows, *view.get('children', {}).get('items', [])]
                models = view.get('local_models', {})
                rows = [dict(row, local_model=models.get(row.get('backend'))) for row in rows]
                fields += ('last_active', 'locality', 'address', 'active_children', 'refreshing_context',
                           'backend', 'local_model', 'context')
                schedule_fields += ('owner_id',)
            def _overview_phase(row):
                phase = row.get('actual_phase')
                if row.get('benched') and phase in ('idle', 'running', 'queued', 'waiting'):
                    return 'benched'
                if phase == 'running':
                    eng = row.get('engine_phase')
                    if eng == 'prefill':
                        return 'prefilling'
                    if eng == 'decode':
                        return 'decoding'
                return phase

            return web.json_response({
                'identities': [{key: (_overview_phase(row) if key == 'actual_phase' else row.get(key)) for key in fields} for row in rows],
                'schedules': [{key: row[key] for key in schedule_fields if key in row}
                              for row in view['schedules'] if row['enabled'] and not row['finished']],
            }, headers=chat.HEADERS)
        if parts[2:] == ['messages']:
            messages = await asyncio.to_thread(chat.history, service['root'], named(request.query['to']),
                                               int(request.query.get('after', 0)),
                                               int(request.query['before']) if 'before' in request.query else None,
                                               user_only=True)
            return web.json_response(messages, headers=chat.HEADERS)
    if request.method == 'POST' and parts[2:] == ['messages']:
        named(body['to'])
        named(body['id'])
        event = await _hub_send(service, chat.ADDRESS, body)
        return web.json_response({'accepted': True, 'id': event['id']}, headers=chat.HEADERS)
    raise web.HTTPNotFound()


async def handle(request):
    service = request.app['service']
    try:
        upload = request.method == 'POST' and request.path.rstrip('/') in ('/dashboard/chat/attachments', '/dashboard/chat/dictate')
        if chat.preview(request, service.get('config', {})):
            if request.path == '/dashboard/chat/paired':
                from . import hub_channel
                return await hub_channel.handle(request, service, _chat)
            body = await request.json() if request.can_read_body and not upload else {}
            return await _chat(request, service, request.path.strip('/').split('/'), body)
        if request.path=='/dashboard/login' and request.method=='GET':
            return dashboard_session.login(service,request)
        if request.path == '/dashboard' and request.method=='GET':
            return web.Response(text=dashboard.page(),content_type='text/html',headers={'Cache-Control':'no-store','Content-Security-Policy':"default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
        if request.path == '/health':
            return web.json_response({'ok': True, 'version': '0.1.0'})
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        body = await request.json() if request.can_read_body and not upload else {}
        parts = request.path.strip('/').split('/')
        admin = hmac.compare_digest(supplied, service['token'])
        metadata_events=parts==['events'] and request.method=='GET' and request.query.get('stream')=='system.tools'
        metadata_auth=False
        if (parts[0] == 'tools' and len(parts) == 2) or (metadata_events and not admin):
            with contextlib.closing(dbs.reader(service['root'])) as db:
                actor = _authenticated_actor(db, service, supplied)
            if actor is None:
                raise web.HTTPUnauthorized()
            if metadata_events:
                await tool(service,actor,'version',{});metadata_auth=True
            else:
                return web.json_response(await tool(service, actor, parts[1], body))
        dashboard_auth=parts[0]=='dashboard' and dashboard_session.authorized(service,request)
        if parts==['dashboard','data'] and request.method=='GET' and request.remote in ('127.0.0.1','::1'):
            fresh=request.query.get('fresh') in ('1','true')
            view=await dashboard.snapshot(service,runtime,fresh=fresh);view['can_control']=bool(admin or dashboard_auth)
            return web.json_response(view,headers={'Cache-Control':'no-store'})
        if parts in (['metrics'], ['dashboard', 'metrics']) and request.method=='GET' and request.remote in ('127.0.0.1','::1'):
            return web.json_response(await dashboard.metrics(service, runtime), headers={'Cache-Control':'no-store'})
        if parts==['dashboard','stream'] and request.method=='GET' and request.remote in ('127.0.0.1','::1'):
            return await dashboard.stream(service,request)
        if not admin and not dashboard_auth and not metadata_auth:
            raise web.HTTPUnauthorized()
        if dashboard_auth and request.method!='GET' and request.headers.get('Origin')!=request.scheme+'://'+request.host:
            raise web.HTTPForbidden(text='dashboard origin mismatch')
        if request.path in ('/sudo/request', '/dashboard/authenticate'):
            from . import sudo_auth
            return await sudo_auth.handle(service, request, body, admin)
        if parts[:2] == ['dashboard', 'transcript'] and request.method == 'GET':
            chat.restrict(request)
            if len(parts) == 2:
                return chat.page('transcript.html')
            if parts[2:] == ['data']:
                return await chat.transcript(service, runtime, named(request.query['to']),
                                             request.query.get('before'), browser=True)
            raise web.HTTPNotFound()
        if parts[:2] == ['dashboard', 'chat']:
            chat.restrict(request)
            return await _chat(request, service, parts, body)
        if parts==['dashboard','logout'] and request.method=='POST':
            service.setdefault('dashboard_sessions',{}).pop(request.cookies.get(dashboard_session.COOKIE,''),None)
            response=web.json_response({'signed_out':True});response.del_cookie(dashboard_session.COOKIE,path='/dashboard');return response
        if parts==['dashboard','tickets'] and request.method=='POST':
            if not admin:raise web.HTTPForbidden()
            return web.json_response(dashboard_session.issue(service))
        if parts==['dashboard','scheduler'] and request.method in ('GET','POST'):
            from . import telemetry
            if request.method=='POST':return web.json_response(await telemetry.set_scheduler(service,body))
            scheduler=(await telemetry.snapshot(service))['scheduler']
            return web.json_response(scheduler)
        if len(parts)==4 and parts[:2]==['dashboard','control'] and request.method=='POST':
            if parts[3] not in ('pause','resume','stop'):raise ValueError('unsupported dashboard control')
            await control_identity(service,named(parts[2]),parts[3],body['id'],hereditary=bool(body.get('hereditary')))
            return web.json_response({'id':parts[2],'action':parts[3],'accepted':True})
        if parts in (['dashboard','pause-all'], ['dashboard','resume-all']) and request.method=='POST':
            action = 'pause' if parts[1] == 'pause-all' else 'resume'
            with contextlib.closing(dbs.reader(service['root'])) as db:
                ids = [item['id'] for item in dbs.objects(db, 'identities') if item.get('state') != 'deleted']
            base_op = str(body.get('id') or dbs.identifier('dash_' + action))
            hereditary = bool(body.get('hereditary')) if action == 'pause' else False
            for ident in ids:
                await control_identity(service, ident, action, f'{base_op}_{ident}', hereditary=hereditary)
            return web.json_response({'action': action, 'identities': ids, 'accepted': True})
        if parts==['dashboard','message'] and request.method=='POST':
            to = named(body['to'])
            text = body.get('text', '')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('message text is required')
            with dbs.transaction(service['root']) as db:
                dbs.require(db, 'identities', to)
                event = publish_tx(db, 'agent.messages', 'message.sent', {'to': to, 'text': text}, 'dashboard', body.get('id'))
            _notify_event(service, event)
            return web.json_response({'accepted': True, 'id': event['id'], 'to': to})
        if parts==['dashboard','spawn'] and request.method=='POST':
            text = body.get('text', '')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('spawn text is required')
            ident = named(body['identity'])
            child = await spawn(service, ident, text, body.get('id') or dbs.identifier('dash_spawn'),
                                backend=body.get('backend') or None, station_id=body.get('station') or None)
            return web.json_response({'accepted': True, 'job': child})
        if parts==['dashboard','viewer'] and request.method=='POST':
            profile = service['config'].get('viewer_profile', 'cointel')
            cmd = [sys.executable, '-m', 'cointos.trial', 'tui', '--profile', profile, '--popup']
            if body.get('job'):
                cmd.extend(['--job', str(body['job'])])
            elif body.get('identity'):
                cmd.extend(['--identity', named(body['identity'])])
            else:
                raise ValueError('viewer requires identity or job')
            subprocess.Popen(cmd, start_new_session=True)
            return web.json_response({'launched': True})
        if parts==['dashboard','discover-models'] and request.method=='POST':
            return web.json_response(await runtime(service, 'backends/discover', {}))
        if not admin and not metadata_auth and parts!=['dashboard','data']:
            raise web.HTTPForbidden()
        if parts == ['dashboard','data'] and request.method=='GET':
            fresh=request.query.get('fresh') in ('1','true')
            return web.json_response(await dashboard.snapshot(service,runtime,fresh=fresh),headers={'Cache-Control':'no-store'})
        if parts == ['scheduled_jobs'] and request.method == 'GET':
            from . import scheduled_ephemera
            return web.json_response(scheduled_ephemera.list_jobs(service['root']))
        if parts == ['external_sessions'] and request.method == 'GET':
            from . import external_sessions
            return web.json_response(external_sessions.list_active(service['root']))
        if parts == ['external_sessions'] and request.method == 'POST':
            from . import external_sessions
            return web.json_response(external_sessions.register(service, body, tool_token))
        if len(parts) == 3 and parts[0] == 'external_sessions' and parts[2] == 'disconnect' and request.method == 'POST':
            from . import external_sessions
            return web.json_response(external_sessions.disconnect(service, named(parts[1]), body.get('registration_id')))
        if len(parts) == 3 and parts[0] == 'external_sessions' and parts[2] == 'inbox' and request.method == 'GET':
            ident = named(parts[1])
            after = int(request.query.get('after', request.headers.get('Last-Event-ID', 0)))
            burst = event_context.Burst()
            settings = {}
            def _unread(cursor):
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    eph = dbs.get(db, 'ephemera', ident) or {}
                    loc = eph.get('backend_location', 'hosted')
                    prov = eph.get('provider')
                    target_ids = {ident}
                    pid = eph.get('pid')
                    client = eph.get('client') or 'opencode'
                    anon_prefix = f'{client}_interactive_'
                    if isinstance(pid, int) and pid > 0:
                        for row in db.execute(
                            "SELECT id FROM objects WHERE kind='ephemera' "
                            "AND json_extract(body, '$.driver')='external' AND json_extract(body, '$.ppid')=?",
                            (pid,),
                        ):
                            # Only fold anonymous fallback MCP subprocesses (no explicit session ID)
                            # into their parent server's inbox; never steal another explicit session's events.
                            if row['id'].startswith(anon_prefix):
                                target_ids.add(row['id'])
                    subs = dbs.active_interactive_subscriptions(db, target_ids)
                    max_row = db.execute('SELECT MAX(seq) AS m FROM events').fetchone()
                    high_water = max(cursor, int(max_row['m']) if max_row and max_row['m'] is not None else cursor)
                    candidates = dbs.inbox_events(db, target_ids, cursor, subs)
                    matched = [ev for ev in candidates
                               if disclosure.readable(db, ev, loc, prov) and (
                                   (ev['stream'] == 'agent.messages' and ev['payload'].get('to') in target_ids)
                                   or any(matches(sub, ev) for sub in subs)
                               )]
                    streams = {sub.get('stream') for sub in subs}
                    has_wildcard = None in streams or '*' in streams
                    watched_streams = tuple(s for s in streams if isinstance(s, str) and s and s != '*')
                    if matched and request.query.get('brief') == '1':
                        settings.clear()
                        settings.update(event_context.display_settings(db, matched, interactive=True))
                    return matched, high_water, target_ids, watched_streams, has_wildcard
            if request.query.get('follow') == '1':
                req_pid_raw = request.query.get('pid')
                if req_pid_raw is not None:
                    try:
                        req_pid = int(req_pid_raw)
                    except ValueError:
                        return web.json_response({'error': 'invalid pid'}, status=400)
                    with contextlib.closing(dbs.reader(service['root'])) as db:
                        eph_row = dbs.get(db, 'ephemera', ident) or {}
                    owner_pid = eph_row.get('pid')
                    if isinstance(owner_pid, int) and owner_pid > 0 and req_pid != owner_pid:
                        return web.json_response(
                            {'error': f'session {ident} is owned by pid {owner_pid}, not {req_pid}'},
                            status=409,
                        )
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    archive_codex = (dbs.get(db, 'ephemera', ident) or {}).get('client') == 'codex'
                stream_token = secrets.token_hex(8)
                owners = service.setdefault('external_inbox_owners', {})
                owners[ident] = stream_token
                _notify_event(service)  # wake any superseded stream for this ident so it exits cleanly
                response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'})
                await response.prepare(request)
                try:
                    while (
                        not service['closing']
                        and owners.get(ident) == stream_token
                        and request.transport is not None
                        and not request.transport.is_closing()
                    ):
                        gen = service.get('event_gen', 0)
                        revision = dbs.file_revision(service['root'] / 'events.sqlite3')
                        events, high_water, target_ids, watched_streams, has_wildcard = _unread(after)
                        for ev in events:
                            if archive_codex:
                                path = service['root'] / 'ephemera' / ident / 'events' / (named(ev['id']) + '.json')
                                event_context.atomic(path, json.dumps(ev))
                            if request.query.get('brief') == '1':
                                job = None
                                key = event_context.event_display.job_id(ev)
                                if key and ev.get('publisher') == 'runtime':
                                    with contextlib.closing(dbs.reader(service['root'])) as db:
                                        job = dbs.get(db, 'ephemera', key)
                                options = settings.get(ev['stream'], {}).copy()
                                preempt = options.pop('preempt', True)
                                ev = dict(ev, brief=event_context.brief(
                                    ev, None, job=job, burst=burst, **options))
                                if not archive_codex:
                                    ev['preempt'] = preempt
                            await response.write(('id: ' + str(ev['seq']) + '\ndata: ' + json.dumps(ev) + '\n\n').encode())
                            after = ev['seq']
                        if not events:
                            after = max(after, high_water)
                            await response.write(('id: ' + str(after) + '\n: keepalive\n\n').encode())
                        else:
                            after = max(after, high_water)
                        while not await _wait_for_event(
                            service, gen, timeout=15.0,
                            streams=watched_streams, recipients=target_ids, wildcard=has_wildcard,
                        ):
                            if revision is None or revision != dbs.file_revision(service['root'] / 'events.sqlite3'):
                                break
                            if request.transport is None or request.transport.is_closing():
                                return response
                            await response.write(b': keepalive\n\n')
                except (ConnectionError, asyncio.CancelledError):
                    pass
                finally:
                    if owners.get(ident) == stream_token:
                        owners.pop(ident, None)
                return response
            return web.json_response(_unread(after)[0])
        if parts == ['scheduled_jobs'] and request.method == 'POST':
            from . import scheduled_ephemera
            return web.json_response(scheduled_ephemera.create_or_update(service, body, await runtime(service, 'backends')))
        if len(parts) == 3 and parts[0] == 'scheduled_jobs' and parts[2] in ('pause', 'resume') and request.method == 'POST':
            from . import scheduled_ephemera
            return web.json_response(scheduled_ephemera.set_paused(service['root'], named(parts[1]), parts[2] == 'pause'))
        if len(parts) == 2 and parts[0] == 'scheduled_jobs' and request.method == 'DELETE':
            from . import scheduled_ephemera
            return web.json_response(scheduled_ephemera.delete_job(service['root'], named(parts[1])))
        if parts == ['backends', 'discover'] and request.method == 'POST':
            return web.json_response(await runtime(service, 'backends/discover', {}))
        if parts == ['checks'] and request.method == 'GET':
            from . import checks
            instances = None
            with contextlib.suppress(Exception):
                instances = await runtime(service, 'instances')
            return web.json_response(checks.run_checks(service['root'], runtime_instances=instances))
        if parts == ['imports', 'check'] and request.method == 'POST':
            await require_runtime(service)
            return web.json_response(bundles.validate(body, service['config'], await runtime(service, 'backends')))
        if parts == ['imports'] and request.method == 'GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return web.json_response(dbs.objects(db, 'imports'))
        if parts == ['imports'] and request.method == 'POST':
            return web.json_response(await bundles.apply(service, body, runtime, save_object, identity_create, publish_tx))
        if len(parts) == 3 and parts[0] == 'imports' and parts[2] == 'activate' and request.method == 'POST':
            return web.json_response(bundles.activate(service, parts[1]))
        if len(parts) == 2 and parts[0] in ('subscriptions','streams') and request.method in ('DELETE','PATCH'):
            kind, ident = parts
            with dbs.transaction(service['root']) as db:
                if request.method == 'DELETE':
                    if kind != 'subscriptions':
                        raise ValueError('stream deletion requires explicit retention policy')
                    existing=dbs.require(db,'subscriptions',ident)
                    if existing.get('system_default'):
                        existing['enabled']=False;dbs.put(db,'subscriptions',ident,existing)
                    else:db.execute('DELETE FROM objects WHERE kind=? AND id=?', (kind,ident))
                    db.execute("UPDATE deliveries SET status='cancelled',error='subscription removed' WHERE subscription=? AND status='pending'", (ident,))
                    return web.json_response({'deleted':ident})
                allowed = {'enabled','delivery_mode'} if kind == 'subscriptions' else {'delivery_mode','public_contacts','preempt'}
                if not set(body) <= allowed:
                    raise ValueError('patch may change only delivery policy')
                if 'delivery_mode' in body:
                    event_context.validate_delivery_mode(body['delivery_mode'])
                if 'preempt' in body:
                    event_context.validate_preempt(body['preempt'])
                if 'public_contacts' in body:
                    if ident != 'agent.messages' or not isinstance(body['public_contacts'], list):
                        raise ValueError('public contacts require the agent.messages stream and a list of identity IDs')
                    for contact in body['public_contacts']:
                        if not isinstance(contact, str):
                            raise ValueError('public contacts must be identity IDs')
                        dbs.require(db, 'identities', contact)
                current = dbs.require(db,kind,ident)
                current.update(body)
                if kind == 'subscriptions' and current.get('enabled', True):
                    conflict = _find_conflicting_model_facing_subscription(db, current, ignore_id=ident)
                    if conflict is not None:
                        raise ValueError(
                            f"target {current['target']} already has an enabled subscription to stream "
                            f"{current['stream']} ({conflict['id']})"
                        )
                dbs.put(db,kind,ident,current)
                if body.get('enabled') is False and kind == 'subscriptions':
                    db.execute("UPDATE deliveries SET status='cancelled',error='subscription disabled' WHERE subscription=? AND status='pending'", (ident,))
            return web.json_response(current)
        if parts == ['identities'] and request.method == 'POST':
            return web.json_response(await identity_create(service, body))
        if parts == ['events', 'import'] and request.method == 'POST':
            rows = body['events']
            if not isinstance(rows, list):
                raise ValueError('events must be a list')
            with dbs.transaction(service['root']) as db:
                imported = [publish_tx(db, item['stream'], item['type'], item['payload'], item['publisher'],
                    item['id'], item.get('causation'), item['at'], dispatch=False) for item in rows]
            return web.json_response({'events': [{'id': item['id'], 'seq': item['seq']} for item in imported], 'woken': 0})
        if parts == ['publication_conflicts'] and request.method == 'GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return web.json_response(dbs.objects(db,'publication_conflicts'))
        if parts == ['events']:
            if request.method == 'POST':
                if (body.get('type') == 'words' and str(body.get('stream')).startswith('voice.')
                        and str(body.get('id')).startswith('speech_') and isinstance(body.get('payload'), dict)
                        and body['payload'].get('recording')):
                    return web.json_response(await _desktop_speech(service, body))
                return web.json_response(publish(service, body))
            after = int(request.query.get('after', request.headers.get('Last-Event-ID', 0)))
            if request.query.get('follow') == '1':
                response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
                await response.prepare(request)
                try:
                    while not service['closing'] and request.transport is not None and not request.transport.is_closing():
                        gen = service.get('event_gen', 0)
                        revision = dbs.file_revision(service['root'] / 'events.sqlite3')
                        with contextlib.closing(dbs.reader(service['root'])) as db:
                            max_row = db.execute('SELECT MAX(seq) AS m FROM events').fetchone()
                            high_water = max(after, int(max_row['m']) if max_row and max_row['m'] is not None else after)
                            events = dbs.events(db, request.query.get('stream'), after)
                        for event in events:
                            await response.write(('id: ' + str(event['seq']) + '\ndata: ' + json.dumps(event) + '\n\n').encode())
                            after = event['seq']
                        after = max(after, high_water)
                        if not events:await response.write(b': keepalive\n\n')
                        follow_stream = request.query.get('stream')
                        while not await _wait_for_event(
                            service, gen, timeout=15.0,
                            streams=(follow_stream,) if follow_stream else (),
                            wildcard=not bool(follow_stream),
                        ):
                            if revision is None or revision != dbs.file_revision(service['root'] / 'events.sqlite3'):
                                break
                            if request.transport is None or request.transport.is_closing():
                                return response
                            await response.write(b': keepalive\n\n')
                except (ConnectionError, asyncio.CancelledError):
                    pass
                return response
            with contextlib.closing(dbs.reader(service['root'])) as db:
                if 'tail' in request.query:
                    limit = max(0, int(request.query['tail']))
                    query = 'SELECT * FROM events WHERE seq>?'
                    args = [after]
                    if 'stream' in request.query:
                        query += ' AND stream=?'
                        args.append(request.query['stream'])
                    rows = db.execute(query + ' ORDER BY seq DESC LIMIT ?', (*args, limit))
                    return web.json_response([dbs.event(row) for row in rows][::-1])
                return web.json_response(dbs.events(db, request.query.get('stream'), after))
        if parts == ['tick'] and request.method == 'POST':
            async with service['delivery_lock']:
                await tick(service)
            return web.json_response({'ok': True})
        if len(parts) == 3 and parts[0] == 'mailboxes' and parts[2] == 'messages':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                dbs.require(db, 'mailboxes', parts[1])
            if request.method == 'POST':
                actor = {'identity': None, 'execution': 'mailbox:' + parts[1]}
                with dbs.transaction(service['root']) as db:
                    dbs.require(db, 'identities', body['to'])
                    event = publish_tx(db, 'agent.messages', 'message.sent',
                        {'to': body['to'], 'text': body['text'], 'reply_to': body.get('reply_to')},
                        actor['execution'], body.get('id'), body.get('reply_to'))
                _notify_event(service, event)
                return web.json_response(event)
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return web.json_response(dbs.events(db, 'mailbox.' + parts[1], int(request.query.get('after', 0))))
        if parts==['controls'] and request.method=='GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:return web.json_response(dbs.objects(db,'control_intents'))
        if parts == ['deliveries']:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                if request.query.get('summary') == '1':
                    counts = dict(db.execute('SELECT status,count(*) FROM deliveries GROUP BY status'))
                    errors = [row[0] for row in db.execute(
                        "SELECT error FROM deliveries WHERE error IS NOT NULL AND error<>'' ORDER BY rowid DESC LIMIT 3")]
                    issues = [dict(row) for row in db.execute(
                        "SELECT event,target,status,error FROM deliveries WHERE status IS NOT 'accepted' "
                        "OR error<>'' ORDER BY rowid DESC LIMIT 10")]
                    return web.json_response({'counts': counts, 'errors': errors[::-1], 'issues': issues[::-1]})
                return web.json_response([dict(row) for row in db.execute(
                    "SELECT d.*, COALESCE(a.ack_required,0) AS ack_required, a.acked_at, "
                    "a.ack_execution, COALESCE(a.replay,0) AS replay, "
                    "CASE WHEN a.delivery IS NULL THEN NULL WHEN a.acked_at IS NULL THEN 'unacked' "
                    "ELSE 'acked' END AS ack_status FROM deliveries d "
                    "LEFT JOIN delivery_acks a ON a.delivery=d.id ORDER BY d.rowid")])
        if parts==['identities'] and request.method=='GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                if 'binding' in request.query:
                    identity = dbs.require(db, 'identities', request.query['binding'])
                    return web.json_response({'instance': identity['instance']})
                identities = dbs.objects(db,'identities')
                if request.query.get('summary') == '1':
                    return web.json_response([{k: item.get(k) for k in ('id','state','station','instance')}
                                              for item in identities])
            async def _identity_view(identity):
                try:observed=await execution_state.snapshot(service,identity['instance'],runtime)
                except Exception as error:observed={'phase':'unknown','error':str(error)}
                return {**identity,'desired_state':identity['state'],'execution_status':observed}
            views=await asyncio.gather(*(_identity_view(identity) for identity in identities))
            return web.json_response(list(views))
        if len(parts)==2 and parts[0]=='ephemera' and request.method=='GET':
            target_id=parts[1]
            with contextlib.closing(dbs.reader(service['root'])) as db:
                job=dbs.get(db,'ephemera',target_id)
                if job is None:
                    job=next((item for item in dbs.objects(db,'ephemera') if item.get('origin')==target_id),None)
                if job is None:
                    raise KeyError('unknown job: '+target_id)
                current=lifecycle.current_job(db,job)
            return web.json_response(current)
        if parts==['ephemera'] and request.method=='GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:jobs=dbs.objects(db,'ephemera')
            async def _job_view(job):
                if job.get('driver') == 'external':
                    return {**job, 'state': job.get('state', 'active')}
                cached = (job.get('result') or {}).get('status') if isinstance(job.get('result'), dict) else None
                if job.get('state') in TERMINAL_JOB_PHASES and isinstance(cached, dict):
                    return execution_state.job_view(job, cached)
                try:
                    return execution_state.job_view(job, await execution_state.snapshot(service, job['id'], runtime))
                except Exception as error:
                    return {**job, 'state': 'unknown', 'runtime_error': str(error)}
            views = await asyncio.gather(*(_job_view(job) for job in jobs))
            return web.json_response(list(views))
        if len(parts) == 1 and parts[0] in ('streams', 'stations', 'sources', 'subscriptions', 'identities', 'ephemera', 'evaluations', 'source_status', 'mailboxes', 'sinks'):
            kind = parts[0]
            if request.method == 'POST':
                if kind in ('ephemera', 'evaluations', 'source_status'):
                    raise ValueError('execution receipts are read-only')
                if kind == 'stations':
                    validate_station_fields(body,require_directory=True)
                    path = Path(body['directory']).expanduser().resolve(strict=True)
                    if not path.is_dir():
                        raise ValueError('station directory must exist')
                    body['directory'] = str(path)
                if kind in ('sources', 'subscriptions'):
                    with contextlib.closing(dbs.reader(service['root'])) as db:
                        dbs.require(db, 'streams', body['stream'])
                    if kind == 'sources':
                        if body.get('kind') == 'filesystem' and 'path' in body and 'file' not in body:
                            if Path(body['path']).expanduser().resolve().is_file():
                                body['file'] = True
                        elif body.get('kind') == 'timer':
                            sources.timer(body, None, time.time())
                    if kind == 'subscriptions':
                        with contextlib.closing(dbs.reader(service['root'])) as db:
                            if body.get('target') == '__interactive__':
                                job = dbs.require(db, 'ephemera', named(body['execution']))
                                if job.get('driver') != 'external' or job.get('state') != 'active':
                                    raise ValueError('expected an active interactive session')
                                stream = dbs.require(db, 'streams', body['stream'])
                                if not spawning.provider_permitted(job.get('backend_location', 'hosted'),
                                        job.get('provider'), spawning.effective_allowed_providers(stream)):
                                    raise ValueError('stream provider policy refuses subscription')
                            elif body.get('sink'):
                                dbs.require(db, 'sinks', body['sink'])
                                if body.get('target') or body.get('condition'):
                                    raise ValueError('sink subscriptions cannot also target/evaluate an identity')
                            else:
                                dbs.require(db, 'identities', body['target'])
                            if body.get('condition'):
                                dbs.require(db, 'streams', body['result_stream'])
                if kind == 'mailboxes':
                    named(body['id'])
                    with dbs.transaction(service['root']) as db:
                        dbs.put_generated_stream(db, {'id': 'mailbox.' + body['id']})
                if kind == 'stations':
                    with dbs.transaction(service['root']) as db:
                        return web.json_response(dbs.put(db, kind, body['id'], body))
                saved = save_object(service, kind, body)
                if kind == 'subscriptions' and body.get('target') == '__interactive__':
                    _notify_event(service)
                if kind == 'sources':
                    _notify_sources(service)
                return web.json_response(saved)
            with contextlib.closing(dbs.reader(service['root'])) as db:
                return web.json_response(dbs.objects(db, kind))
        if len(parts) == 3 and parts[0] in ('identities', 'ephemera') and parts[2] == 'backend-policy' and request.method in ('GET', 'PUT'):
            with dbs.transaction(service['root']) as db:
                agent = dbs.require(db, parts[0], parts[1])
                policy_id = backend_access.key(agent)
                if request.method == 'PUT':
                    if set(body) != {'providers'}:
                        raise ValueError('backend policy requires providers')
                    return web.json_response(backend_access.set_policy(db, policy_id, body['providers']))
                return web.json_response(dbs.require(db, 'backend_policies', policy_id))
        if len(parts) == 3 and parts[0] == 'identities' and parts[2] == 'context' and request.method == 'GET':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                identity = dbs.require(db, 'identities', parts[1])
            folder = event_context.identity_directory(service['root'], identity)
            path = folder / 'context/window.json'
            return web.json_response(json.loads(path.read_text()) if path.exists() else None)
        if len(parts) == 3 and parts[0] == 'identities' and parts[2] == 'spawn-stations' and request.method == 'POST':
            with dbs.transaction(service['root']) as db:
                identity = dbs.require(db, 'identities', parts[1])
                raw = body.get('stations') if 'stations' in body else body.get('station')
                granted = _grant_spawn_stations(service, db, identity, raw)
            return web.json_response({'id': identity['id'], 'spawn_stations': granted})
        if len(parts) == 3 and parts[0] == 'identities' and parts[2] == 'self-wake' and request.method in ('GET', 'POST'):
            if request.method == 'POST':
                configure_identity_flag(service, parts[1], body, 'self_wake')
            with contextlib.closing(dbs.reader(service['root'])) as db:
                identity = dbs.require(db, 'identities', parts[1])
                used, _ = self_wake.usage(db, parts[1], time.time())
            return web.json_response({'id': parts[1], 'self_wake': identity['definition'].get('self_wake') is True,
                                      'self_wake_per_day': self_wake.budget(identity['definition']),
                                      'self_wake_used_24h': used})
        if len(parts) == 3 and parts[0] == 'identities' and parts[2] == 'local-agent':
            if request.method == 'GET':
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    identity = dbs.require(db, 'identities', parts[1])
                return web.json_response({'id': parts[1], 'local_agent_exempt': bool((identity.get('definition') or {}).get('local_agent_exempt', False))})
            if request.method == 'POST':
                return web.json_response(await configure_local_agent(service, parts[1], body))
        if len(parts) == 3 and parts[0] == 'identities' and parts[2] in ('backend','binding') and request.method=='POST':
            async with service['delivery_lock']:
                return web.json_response(await change_backend(service,parts[1],body))
        if (len(parts) == 3 and parts[0] in ('identities', 'ephemera')
                and parts[2] == 'wipe' and request.method == 'POST'):
            from . import wipe
            return web.json_response(await wipe.agent(service, named(parts[1]), named(body['id']), parts[0]))
        if len(parts) == 3 and parts[0] == 'identities' and request.method == 'POST':
            return web.json_response(await control_identity(service,parts[1],parts[2],body.get('id'),hereditary=bool(body.get('hereditary'))))
        if len(parts) == 3 and parts[0] == 'ephemera' and parts[2] in ('pause','resume','stop','delete') and request.method == 'POST':
            with contextlib.closing(dbs.reader(service['root'])) as db:
                job = _resolve_ephemeral(db, parts[1])
            return web.json_response(await _control_ephemeral_impl(
                service, job, parts[2], body.get('id') or body.get('operation'), job['parent'],
                hereditary=bool(body.get('hereditary')),
            ))
        raise web.HTTPNotFound()
    except PublicationConflict as error:
        return web.json_response({'error':str(error),'code':'publication_id_conflict','retryable':False},status=400)
    except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException) as error:
        return web.json_response(
            {'error': f'scheduler temporarily unavailable: {error}', 'code': 'scheduler_unavailable', 'retryable': True},
            status=503,
            headers={'Retry-After': '2'},
        )
    except (ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        detail=str(error);status=400
        if detail.startswith('HTTP ') and detail[5:8].isdigit() and detail[8:10]==': ':
            upstream=int(detail[5:8])
            if 400<=upstream<=599:status=upstream;detail=detail[10:]
        return web.json_response({'error': detail}, status=status)


def migrate_local_only(root):
    """Strip legacy local_only/disclosure_local_only from stored cointos objects, preserving allowed_providers."""
    with dbs.transaction(root) as db:
        rows = db.execute("SELECT kind, id, body FROM objects WHERE body LIKE '%local_only%'").fetchall()
        for row in rows:
            kind, ident = row['kind'], row['id']
            obj = json.loads(row['body'])
            changed = False
            if isinstance(obj, dict):
                if 'local_only' in obj or 'disclosure_local_only' in obj:
                    obj = spawning.normalize_providers(obj)
                    changed = True
                if isinstance(obj.get('options'), dict) and isinstance(obj['options'].get('station'), dict):
                    st = obj['options']['station']
                    if 'local_only' in st or 'disclosure_local_only' in st:
                        obj['options']['station'] = spawning.normalize_providers(st)
                        changed = True
                if isinstance(obj.get('definition'), dict):
                    defn = obj['definition']
                    if 'local_only' in defn or 'disclosure_local_only' in defn:
                        obj['definition'] = spawning.normalize_providers(defn)
                        changed = True
            if changed:
                dbs.put(db, kind, ident, obj)


async def close_service(service):
    """Stop every parked reader so graceful shutdown cannot outlast the health window."""
    service['closing'] = True
    _notify_event(service);_notify_sources(service)
    # SSE relays can be parked in a bounded upstream read or retry backoff;
    # cancel them so a restart never waits out those timeouts.
    for task in tuple(service.get('stream_tasks',())):task.cancel()
    if service.get('root') is not None:
        dbs.close_watcher(service)


def migrate_priority_field(root):
    """One-time migration of persisted identity/ephemeral weight -> priority."""
    def _migrate_dict(d):
        changed = False
        if 'weight' in d:
            w = d.pop('weight')
            if isinstance(w, (int, float)) and not isinstance(w, bool) and math.isfinite(w) and w > 0:
                d['priority'] = w
            changed = True
        p = d.get('priority')
        if p is not None and (isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0):
            d.pop('priority', None)
            changed = True
        return changed

    with dbs.transaction(root) as db:
        for ident in dbs.objects(db, 'identities'):
            defn = ident.get('definition')
            if isinstance(defn, dict) and _migrate_dict(defn):
                dbs.put(db, 'identities', ident['id'], ident)
                try:
                    cfg_path = event_context.identity_directory(root, ident) / 'agent.json'
                    if cfg_path.is_file():
                        cfg = json.loads(cfg_path.read_text())
                        if _migrate_dict(cfg):
                            event_context.atomic(cfg_path, json.dumps(cfg, indent=2) + '\n')
                except OSError:
                    pass
        for job in dbs.objects(db, 'ephemera'):
            opts = job.get('options')
            if isinstance(opts, dict) and _migrate_dict(opts):
                dbs.put(db, 'ephemera', job['id'], job)


def application(root, config, url):
    from . import expiry
    expiry.seconds(config)
    priorities.validate(config)
    event_priority.validate(config)
    root = dbs.initialize(root)
    chat_media.reconcile(root)
    migrate_local_only(root)
    backend_access.migrate(root)
    migrate_priority_field(root)
    service = {'root': root, 'config': {'poll_seconds': 0.25, **config}, 'url': url,
               'runtime_token': Path(config['scheduler_token_file']).expanduser().read_text().strip(),
               'token': secret(root), 'closing': False, 'source_locks': {}, 'source_tasks': {}, 'delivery_lock': asyncio.Lock(),'wake':asyncio.Event()}
    with dbs.transaction(root) as db:
        message_stream = dbs.get(db, 'streams', 'agent.messages') or {'id':'agent.messages','delivery_mode':'inject'}
        if message_stream.get('recipient_field') != 'payload.to':
            message_stream['recipient_field'] = 'payload.to'
            dbs.put(db, 'streams', 'agent.messages', message_stream)
        lifecycle.ensure_subscriptions(db)
        dbs.put_generated_stream(db, {'id': 'user.messages'})
        dbs.put_generated_stream(db, {'id': 'agent.jobs'})
        for parent in dbs.objects(db,'identities'):
            old=dbs.get(db,'subscriptions','jobs.'+parent['id'])
            generated={'id':'jobs.'+parent['id'],'stream':'agent.jobs','target':parent['id'],'equals':{'payload.parent':parent['id']}}
            if old==generated:
                old['enabled']=False;dbs.put(db,'subscriptions',old['id'],old)
        for job in dbs.objects(db,'ephemera'):
            lifecycle.ensure_job_message_inbox(db,job)
            if job.get('condition') and 'notify_parent' not in job:job['notify_parent']=False
            job_lifecycle.ensure(db,job)
    tool_catalog_revision(service)
    with dbs.transaction(root) as db:ensure_system_subscriptions(db)
    app = web.Application(client_max_size=0)
    app['service'] = service
    app.router.add_route('*', '/{tail:.*}', handle)
    def start_push():
        if service.get('push_enabled') and (not service.get('push_task') or service['push_task'].done()):
            service['push_task']=asyncio.create_task(push_loop())
    def _rss_mb():
        try:
            parts = Path('/proc/self/statm').read_text().split()
            return (int(parts[1]) * os.sysconf('SC_PAGE_SIZE')) / (1024 * 1024)
        except Exception:
            return 0.0

    max_rss_mb = float(os.environ.get('COINTOS_MAX_RSS_MB', service['config'].get('max_rss_mb', 1024)))

    async def background():
        last_rss_check = 0.0
        while not service['closing']:
            service['wake'].clear()
            now_mono = time.monotonic()
            if max_rss_mb > 0 and (now_mono - last_rss_check) >= 30.0:
                last_rss_check = now_mono
                rss = _rss_mb()
                if rss > max_rss_mb:
                    import gc as _gc
                    _gc.collect()
                    with contextlib.suppress(Exception):
                        import ctypes as _ctypes
                        _ctypes.CDLL('libc.so.6').malloc_trim(0)
                    rss = _rss_mb()
                    if rss > max_rss_mb:
                        sys.stderr.write(f'cointos watchdog: RSS {rss:.1f} MiB exceeds {max_rss_mb:.0f} MiB cap after GC/trim; exiting for clean restart.\n')
                        sys.stderr.flush()
                        os._exit(75)
            try:
                if not service.get('runtime_synced'):await sync_runtime_metadata(service,start_push=start_push)
                with contextlib.closing(dbs.reader(root)) as db:
                    configured=[row[0] for row in db.execute("SELECT id FROM objects WHERE kind='sources'")]
                    errored={item['execution'] for item in dbs.objects(db,'job_observation_errors')}
                for source_id in configured:
                    previous=service['source_tasks'].get(source_id)
                    if previous is None or previous.done():
                        if previous and not previous.cancelled():
                            error=previous.exception()
                            if error is not None:
                                with dbs.transaction(root) as db:
                                    dbs.put(db,'source_status',source_id,{'ok':False,'error':str(error),'at':time.time()})
                        service['source_tasks'][source_id]=asyncio.create_task(source_loop(source_id))
                async with service['delivery_lock']:
                    await tick(service,poll=False,reconcile_runtime=not service.get('push_enabled'),
                        owners=errored if service.get('push_enabled') else None,respect_backoff=True)
            except Exception as error:
                with dbs.transaction(root) as db:dbs.put(db,'service_status','poller',{'error':str(error),'at':time.time()})
            try:
                await self_wake.poll(service, publish_tx, _notify_event)
            except Exception as error:
                print(f'self-wake sample skipped: {error}', file=sys.stderr)
            if service.get('push_enabled') and not errored:
                idle_timeout = _delivery_idle_timeout(service, time.monotonic())
            else:
                idle_timeout = service['config']['poll_seconds']
            try:await asyncio.wait_for(service['wake'].wait(),timeout=idle_timeout)
            except asyncio.TimeoutError:pass
    async def source_loop(ident):
        file_watcher = None
        watched_signature = None
        loop = asyncio.get_running_loop()
        try:
            while not service['closing']:
                delay = service['config']['poll_seconds']
                src_gen = service.get('source_gen', 0)
                use_file_watch = False
                try:
                    source, _, _ = _source_state(service, ident)
                    if source is None:
                        return
                    enabled = source.get('enabled', True)
                    kind = source.get('kind')
                    if kind in ('files', 'filesystem') and enabled:
                        sig = (source.get('path'), source.get('glob'), source.get('file'),
                               tuple(source.get('read_roots') or ()), tuple(source.get('forbidden_roots') or ()))
                        if file_watcher is None or watched_signature != sig:
                            if file_watcher is not None:
                                file_watcher.close()
                            file_watcher = sources.FileWatcher(source)
                            watched_signature = sig
                        # Arm/refresh kernel inotify watches BEFORE scanning so no edit is missed.
                        if file_watcher.refresh():
                            file_watcher.drain()
                            use_file_watch = True
                    elif file_watcher is not None:
                        file_watcher.close()
                        file_watcher = None
                        watched_signature = None
                    if enabled:
                        cursor = await poll_source(service, source)
                    if not enabled:
                        delay = None
                    elif kind == 'startup' and isinstance(cursor, dict) and cursor.get('fired'):
                        delay = None
                    elif kind == 'timer':
                        if isinstance(cursor, dict) and cursor.get('finished'):
                            delay = None
                        elif isinstance(cursor, dict) and isinstance(cursor.get('next'), (int, float)):
                            delay = max(0.05, min(3600.0, float(cursor['next']) - time.time()))
                        else:
                            delay = source.get('poll_seconds', delay)
                    elif use_file_watch:
                        # Complete inotify coverage needs no periodic polling; partial coverage
                        # (e.g. >256 recursive subdirs) keeps a coarse safety resync.
                        delay = None if file_watcher.complete else max(30.0, float(source.get('poll_seconds', delay)))
                    else:
                        delay = source.get('poll_seconds', delay)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    with dbs.transaction(root) as db:
                        dbs.put(db, 'source_status', ident, {'ok': False, 'error': str(error), 'at': time.time()})
                if service.get('source_gen', 0) == src_gen and not service['closing']:
                    waiter = asyncio.Event()
                    waiters = service.setdefault('source_waiters', set())
                    waiters.add(waiter)
                    fd_added = False
                    if use_file_watch and file_watcher is not None and file_watcher.fd >= 0:
                        if file_watcher.drain():
                            waiter.set()
                        else:
                            def _on_fs_event(w=waiter, fw=file_watcher):
                                fw.drain()
                                w.set()
                            loop.add_reader(file_watcher.fd, _on_fs_event)
                            fd_added = True
                    try:
                        if service.get('source_gen', 0) == src_gen and not service['closing'] and not waiter.is_set():
                            if delay is None:
                                await waiter.wait()
                            else:
                                try:
                                    await asyncio.wait_for(waiter.wait(), timeout=delay)
                                except asyncio.TimeoutError:
                                    pass
                    finally:
                        if fd_added and file_watcher is not None and file_watcher.fd >= 0:
                            loop.remove_reader(file_watcher.fd)
                        waiters.discard(waiter)
        finally:
            if file_watcher is not None:
                file_watcher.close()
    async def work_loop(config):
        adapter=importlib.import_module(config['module'])
        base_delay = float(config.get('poll_seconds', 5))
        failures = 0
        last_err = None
        while not service['closing']:
            try:
                async with service['delivery_lock']:
                    await adapter.observe(service,config,publish_tx)
                failures = 0
                if last_err is not None:
                    last_err = None
                    with dbs.transaction(root) as db:
                        dbs.put(db,'service_status','work_observer',{'ok':True,'at':time.time()})
                delay = base_delay
            except Exception as error:
                failures += 1
                err_name = type(error).__name__
                if err_name != last_err:
                    last_err = err_name
                    with dbs.transaction(root) as db:
                        dbs.put(db,'service_status','work_observer',{'ok':False,'error':err_name,'at':time.time()})
                delay = min(300.0, base_delay * (2 ** min(failures, 6)))
            await asyncio.sleep(delay)

    async def context_pressure_sweep():
        """Give continuously busy non-compacting agents a safe yield point."""
        with contextlib.closing(dbs.reader(root)) as db:
            identities = [item for item in dbs.objects(db, 'identities')
                          if item.get('state') == 'active' and item.get('instance')]
            jobs = [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM objects WHERE kind='ephemera' AND json_extract(body,'$.compaction')=0 "
                "AND json_extract(body,'$.admission')='accepted' AND json_extract(body,'$.successor') IS NULL "
                "AND COALESCE(json_extract(body,'$.state'),'active') IN ('active','queued','idle','waiting','running')")]
            held = {row[0] for row in db.execute(
                "SELECT id,json_extract(body,'$.state') FROM objects WHERE kind='context_controls'")
                    if row[1] in context_control.HELD}
        actions = []
        monitoring_needed = False
        for identity in identities + jobs:
            job = 'instance' not in identity
            owner = identity['id'] if job else identity['instance']
            target = context_control.job_target(identity) if job else identity['id']
            if not job:
                folder = event_context.identity_directory(root, identity)
                try:
                    configured, _ = await asyncio.to_thread(
                        event_context.configuration, folder, service['config'].get('global_tree'))
                except Exception:
                    continue
                if identity['id'] not in held and (
                        configured.get('compaction', identity.get('compaction', True))
                        or configured.get('context_reset_threshold') is None):
                    continue
            monitoring_needed = True
            lock = service.setdefault('context_rollover_locks', {}).setdefault(target, asyncio.Lock())
            async with lock:
                try:
                    result = await context_control.advance(
                        service, owner, 'pressure_' + dbs.digest([owner, int(time.time())])[:24],
                        runtime, station_binding, execution)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    with dbs.transaction(root) as db:
                        dbs.put(db, 'service_status', 'context_pressure.' + owner, {
                            'ok': False, 'error': type(error).__name__, 'at': time.time()})
                    continue
            if result:
                actions.append({'identity': identity['id'], **result})
        if actions:
            with dbs.transaction(root) as db:
                dbs.put(db, 'service_status', 'context_pressure', {
                    'ok': True, 'actions': actions, 'at': time.time()})
        return monitoring_needed

    async def context_pressure_loop():
        interval = max(5.0, float(service['config'].get('context_pressure_seconds', 15.0)))
        wake = service.setdefault('context_pressure_wake', asyncio.Event())
        while not service['closing']:
            wake.clear()
            needed = False
            try:
                needed = await context_pressure_sweep()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                with dbs.transaction(root) as db:
                    dbs.put(db, 'service_status', 'context_pressure', {
                        'ok': False, 'error': type(error).__name__, 'at': time.time()})
            if service['closing']:
                break
            try:
                if needed:
                    await asyncio.wait_for(wake.wait(), timeout=interval)
                else:
                    # No active non-compacting/held identities: sleep until a lifecycle event or config change wakes us.
                    await wake.wait()
            except asyncio.TimeoutError:
                pass

    async def push_loop():
        while not service['closing']:
            try:
                async with service['delivery_lock']:
                    await tick(service,poll=False,reconcile_runtime=False,owners=None,respect_backoff=True)
                with contextlib.closing(dbs.reader(root)) as db:
                    after=(dbs.get(db,'runtime_cursors','push') or {'after':0})['after']
                async for record in runtime_feed.iter_lifecycle_events(service['config']['scheduler_url'],service['runtime_token'],after=after,sock_read_timeout=service['config'].get('lifecycle_sock_read_timeout',60.0),reconnect_delay=service['config'].get('lifecycle_reconnect_seconds',0.25)):
                    wake_viewer(service,record)
                    if record.get('kind') == 'local_agent.prefill_hell':
                        _alert_prefill_hell(service, record)
                    if record.get('kind') in ('instance.resume', 'context.exhausted', 'daemon.ready'):
                        _clear_owner_delivery_backoff(service, record.get('owner'))
                    async with service['delivery_lock']:
                        # Observe jobs before committing the cursor, so a failed observation replays.
                        await _observe_jobs(service, {record['owner']}, True)
                        lifecycle.consume(service,record,publish_tx)
                        if record.get('kind') in ('request.complete', 'native.turn.complete', 'request.running'):
                            cp_wake = service.get('context_pressure_wake')
                            if cp_wake is not None:
                                cp_wake.set()
                        if record.get('kind') in ('request.complete', 'native.turn.complete'):
                            with contextlib.closing(dbs.reader(root)) as db:
                                actor_identity = (dbs.get(db, 'actors', record['owner']) or {}).get('identity', record['owner'])
                                job = dbs.get(db, 'ephemera', record['owner'])
                                if job:
                                    actor_identity = context_control.job_target(job)
                            lock = service.setdefault('context_rollover_locks', {}).setdefault(
                                actor_identity, asyncio.Lock())
                            async with lock:
                                try:
                                    await context_control.advance(service,record['owner'],(record.get('data') or {}).get('id',''),runtime,station_binding,execution)
                                except Exception as rollover_err:
                                    with dbs.transaction(root) as db:
                                        dbs.put(db,'service_status','context_rollover',{'ok':False,'owner':record['owner'],'error':str(rollover_err),'at':time.time()})
                        replay_unacked(service)
                        await _drain_deliveries(service, True)
                        with dbs.transaction(root) as db:
                            dbs.put(db,'service_status','runtime_push',{'ok':True,'revision':record['seq'],'at':time.time()})
            except asyncio.CancelledError:raise
            except Exception as error:
                with dbs.transaction(root) as db:
                    dbs.put(db,'service_status','runtime_push',{'ok':False,'error':str(error),'at':time.time()})
                await asyncio.sleep(min(service['config'].get('push_retry_seconds',1.0),service['config']['poll_seconds']))

    async def startup(app):
        owner = (root / 'controller.lock').open('a')
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            owner.close()
            raise RuntimeError('another controller owns this state root') from None
        service['owner_lock'] = owner
        service['_wal_anchor'] = dbs.connect(root)
        service['ack_replay_pending'] = True
        with dbs.transaction(root) as db:
            db.execute("UPDATE deliveries SET status='pending' WHERE status='admitting'")
            db.execute("UPDATE deliveries SET status='uncertain',error='controller stopped during outbound delivery' WHERE status='sending'")
        await sync_runtime_metadata(service,start_push=start_push)
        service['work_tasks']=[asyncio.create_task(work_loop(config)) for config in service['config'].get('work_observers',[])]
        service['work_tasks'].append(asyncio.create_task(expiry.run(service, runtime)))
        service['task'] = asyncio.create_task(background())
        service['context_pressure_task'] = asyncio.create_task(context_pressure_loop())
        start_push()
    async def cleanup(app):
        service['closing'] = True
        if streams := service.get('hub_speech'):
            from . import hub_speech
            await hub_speech.shutdown(streams)
        cp_wake = service.get('context_pressure_wake')
        if cp_wake is not None:
            cp_wake.set()
        for waiter in list(service.get('source_waiters') or ()):
            waiter.set()
        tasks = [service['task'], *service.get('viewer_tasks',{}).values(), *service.get('work_tasks',[]), *service['source_tasks'].values(), *([service['push_task']] if service.get('push_task') else []), *([service['context_pressure_task']] if service.get('context_pressure_task') else [])]
        tasks.extend(tail.task for tail in service.get('transcript_tails', {}).values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        anchor = service.pop('_wal_anchor', None)
        if anchor is not None:
            with contextlib.suppress(Exception):
                anchor.close()
        dbs.close_watcher(service)
        service['owner_lock'].close()
    async def shutdown(app):
        if approvals := service.get('sudo_approvals'):
            for key in list(approvals.pending):
                approvals.decide(key, False)
        await close_service(service)
    app.on_startup.append(startup)
    app.on_shutdown.append(shutdown)
    app.on_cleanup.append(cleanup)
    return app
