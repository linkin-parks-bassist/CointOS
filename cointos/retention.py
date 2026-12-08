"""Retention and privacy pruning for upper-layer durable state."""
import contextlib
import json
from pathlib import Path
from . import context, storage as dbs

TOMBSTONE = {'content_retained': False}
ACTIVE_DELIVERY_STATUSES = frozenset({'pending', 'admitting', 'sending', 'uncertain', 'evaluating'})
FINISHED_OBLIGATION_STATES = frozenset({
    'completed', 'complete', 'finished', 'done',
    'cancelled', 'canceled', 'closed', 'expired', 'failed', 'retired',
})
RECURRING_TIMER_KEYS = ('every_seconds', 'cron', 'daily')


def _is_private(identity):
    definition = identity.get('definition')
    if not isinstance(definition, dict):
        return False
    privacy = definition.get('privacy')
    return isinstance(privacy, dict) and privacy.get('diagnostics') is False


def _read_window_file(path):
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    events = data.get('events')
    if not isinstance(events, list):
        return None
    return {item for item in events if isinstance(item, str)}


def _window_events(root, identity):
    return _read_window_file(context.identity_directory(root, identity) / 'context' / 'window.json')


def _ephemeral_window_events(root, origin):
    return _read_window_file(Path(root) / 'ephemera' / origin / 'context' / 'window.json')


def _event_history_policies(root, identity):
    policies = []
    config_path = context.identity_directory(root, identity) / 'agent.json'
    if config_path.is_file():
        try:
            config = json.loads(config_path.read_text())
            if isinstance(config, dict) and isinstance(config.get('event_history'), dict):
                policies.append(config['event_history'])
        except (OSError, ValueError):
            pass
    definition = identity.get('definition')
    if isinstance(definition, dict) and isinstance(definition.get('event_history'), dict):
        if definition['event_history'] not in policies:
            policies.append(definition['event_history'])
    return policies


def _matches_history(event, policies):
    for policy in policies:
        include = policy.get('include', [])
        if not isinstance(include, list):
            continue
        for rule in include:
            if not isinstance(rule, dict):
                continue
            if rule.get('stream') != event['stream']:
                continue
            equals = rule.get('equals', {})
            if isinstance(equals, dict) and all(
                context.field(event, path) == expected for path, expected in equals.items()
            ):
                return True
    return False


def _parse_request_id(raw_request):
    if not isinstance(raw_request, str) or not raw_request:
        return None
    try:
        parsed = json.loads(raw_request)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    req_id = parsed.get('id')
    return req_id if isinstance(req_id, str) and req_id else None


def _owned_by_identity(event, ident_id, policies, executions, ephemera_ids, ephemera_origins, delivered_events):
    if _matches_history(event, policies):
        return True
    publisher = event.get('publisher') or ''
    if publisher == ident_id or publisher in ephemera_ids:
        return True
    if publisher.startswith('source:schedule.' + ident_id + '.'):
        return True
    if event['id'] in delivered_events:
        return True
    stream = event.get('stream') or ''
    if stream == 'agent.schedule.' + ident_id:
        return True
    if stream in {'agent.lifecycle.' + origin for origin in ephemera_origins}:
        return True
    payload = event.get('payload')
    if isinstance(payload, dict):
        if payload.get('sender') == ident_id or payload.get('sender') in ephemera_ids:
            return True
        if payload.get('to') == ident_id or payload.get('to') in ephemera_ids:
            return True
        if payload.get('identity') == ident_id or payload.get('parent') == ident_id:
            return True
        if payload.get('target') == ident_id:
            return True
        if payload.get('execution') in executions:
            return True
    return False


def _source_belongs_to_private(source, private_ids, subscriptions):
    source_id = source.get('id') or ''
    stream = source.get('stream') or ''
    for ident_id in private_ids:
        if source_id.startswith('schedule.' + ident_id + '.'):
            return True
        if stream == 'agent.schedule.' + ident_id:
            return True
    targets = set()
    for sub in subscriptions:
        if sub.get('stream') != stream:
            continue
        equals = sub.get('equals') or {}
        if 'publisher' in equals and equals['publisher'] != 'source:' + source_id:
            continue
        target = sub.get('target')
        if target:
            targets.add(target)
    if targets:
        return targets <= private_ids
    return source.get('owner') in private_ids


def _vacuum_and_checkpoint(root):
    conn = dbs.connect(root)
    try:
        conn.isolation_level = None
        conn.execute('VACUUM')
        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:
        conn.close()


def prune(service, completed_requests=None):
    """Prune retained payloads and projections for private-profile identities.

    Returns metadata-only counts without exposing payloads or content.
    """
    root = Path(service['root']) if isinstance(service, dict) else Path(service)
    completed = set(completed_requests) if completed_requests is not None else set()

    events_tombstoned = 0
    delivery_requests_scrubbed = 0
    ephemera_compacted = 0
    event_files_deleted = 0
    obligations_scrubbed = 0
    sources_scrubbed = 0
    private_modified = False

    with dbs.transaction(root) as db:
        identities = dbs.objects(db, 'identities')
        private_identities = {item['id']: item for item in identities if _is_private(item)}
        if not private_identities:
            return {
                'events_tombstoned': 0,
                'delivery_requests_scrubbed': 0,
                'event_files_deleted': 0,
                'obligations_scrubbed': 0,
                'sources_scrubbed': 0,
                'vacuumed': False,
            }

        private_ids = set(private_identities)
        actors = dbs.objects(db, 'actors')
        ephemera = dbs.objects(db, 'ephemera')
        subscriptions = dbs.objects(db, 'subscriptions')
        obligations = dbs.objects(db, 'obligations')
        sources = dbs.objects(db, 'sources')
        delivery_rows = [dict(row) for row in db.execute(
            'SELECT d.*, a.ack_required, a.acked_at FROM deliveries d '
            'LEFT JOIN delivery_acks a ON a.delivery=d.id ORDER BY d.rowid')]
        all_events = dbs.events(db)

        window_by_identity = {item['id']: _window_events(root, item) for item in identities}
        for identity in identities:
            if window_by_identity[identity['id']] is None:
                policies = _event_history_policies(root, identity)
                if policies:
                    keep = set()
                    delivered_ids = context.delivered_event_ids(db, identity['id'])
                    for policy in policies[:1]:
                        try:
                            keep.update(
                                e['id'] for e in context.window(
                                    context.selected(all_events, policy, delivered_ids=delivered_ids),
                                    policy,
                                )
                            )
                        except ValueError:
                            pass
                    window_by_identity[identity['id']] = keep
                else:
                    window_by_identity[identity['id']] = (
                        {e['id'] for e in all_events if e['publisher'] == identity['id'] or e.get('payload', {}).get('to') == identity['id']}
                        if _is_private(identity) else set()
                    )

        delivered_to = {}
        active_delivery_events = set()
        for row in delivery_rows:
            target = row['target']
            event_id = row['event']
            delivered_to.setdefault(target, set()).add(event_id)
            status = row['status']
            if status in ACTIVE_DELIVERY_STATUSES:
                active_delivery_events.add(event_id)
            elif status == 'accepted' and row.get('ack_required') and row.get('acked_at') is None:
                # A retained subscription delivery must keep its event and request
                # until the receiving agent acknowledges it.
                active_delivery_events.add(event_id)
            elif status == 'accepted' and row['request']:
                req_id = _parse_request_id(row['request'])
                if req_id is not None and req_id in completed:
                    db.execute('UPDATE deliveries SET request=NULL WHERE id=?', (row['id'],))
                    delivery_requests_scrubbed += 1
                    if target in private_ids:
                        private_modified = True
                else:
                    active_delivery_events.add(event_id)
            elif row['request']:
                db.execute('UPDATE deliveries SET request=NULL WHERE id=?', (row['id'],))
                delivery_requests_scrubbed += 1
                if target in private_ids:
                    private_modified = True

        global_keep_events = set(active_delivery_events)
        for keep_ids in window_by_identity.values():
            global_keep_events.update(keep_ids)
        active_origins = {
            job.get('origin', job['id'])
            for job in ephemera
            if not job.get('successor') and job.get('state') != 'deleted'
        }
        for origin in active_origins:
            ephemeral_keep = _ephemeral_window_events(root, origin)
            if ephemeral_keep:
                global_keep_events.update(ephemeral_keep)

        identity_meta = {}
        for ident_id, identity in private_identities.items():
            ephemera_ids = {job['id'] for job in ephemera if job.get('parent') == ident_id}
            ephemera_origins = {
                job.get('origin', job['id']) for job in ephemera if job.get('parent') == ident_id
            }
            executions = {
                *(item['execution'] for item in actors if item.get('identity') == ident_id),
                *ephemera_ids,
            }
            if identity.get('instance'):
                executions.add(identity['instance'])
            identity_meta[ident_id] = (
                _event_history_policies(root, identity),
                executions,
                ephemera_ids,
                ephemera_origins,
                delivered_to.get(ident_id, set()),
            )

        tombstone_json = dbs.canonical(TOMBSTONE)
        sources_with_active_deliveries = set()
        for event in all_events:
            if event['id'] in active_delivery_events:
                publisher = event.get('publisher') or ''
                if publisher.startswith('source:'):
                    sources_with_active_deliveries.add(publisher[len('source:'):])
                continue
            if event['id'] in global_keep_events:
                continue
            if event['payload'] == TOMBSTONE:
                continue
            if any(
                _owned_by_identity(event, ident_id, *meta)
                for ident_id, meta in identity_meta.items()
            ):
                db.execute('UPDATE events SET payload=? WHERE id=?', (tombstone_json, event['id']))
                events_tombstoned += 1

        for respawn in dbs.objects(db,'respawns'):
            input_record=respawn.get('input')
            if respawn.get('state')=='accepted' and isinstance(input_record,dict) and input_record.get('id') in completed:
                actor=dbs.get(db,'actors',respawn['execution'])
                if actor and actor['identity'] in private_ids:
                    respawn.pop('input');respawn['input_retained']=False
                    dbs.put(db,'respawns',respawn['id'],respawn);delivery_requests_scrubbed+=1

        for obligation in obligations:
            ob_id = obligation.get('id') or ''
            owner = obligation.get('identity')
            owned = (
                owner in private_ids
                or any(ob_id.startswith('obligation.' + ident_id + '.') for ident_id in private_ids)
            )
            if not owned:
                continue
            if obligation.get('state') not in FINISHED_OBLIGATION_STATES:
                continue
            if 'instruction' in obligation:
                obligation.pop('instruction')
                dbs.put(db, 'obligations', ob_id, obligation)
                obligations_scrubbed += 1

        for source in sources:
            if source.get('kind') != 'timer':
                continue
            if 'message' not in source:
                continue
            if any(key in source for key in RECURRING_TIMER_KEYS):
                continue
            if not _source_belongs_to_private(source, private_ids, subscriptions):
                continue
            cursor = dbs.get(db, 'cursors', source['id'])
            if not (isinstance(cursor, dict) and cursor.get('finished') is True):
                continue
            if source['id'] in sources_with_active_deliveries:
                continue
            source.pop('message')
            dbs.put(db, 'sources', source['id'], source)
            sources_scrubbed += 1

        for job in ephemera:
            if job.get('state') not in ('complete', 'failed', 'deleted', 'cancelled', 'stopped'):
                continue
            res = job.get('result')
            if not isinstance(res, dict):
                continue
            changed = False
            st = res.get('status')
            if isinstance(st, dict) and 'requests' in st:
                req_list = st.get('requests') if isinstance(st.get('requests'), list) else []
                compact_counts = {
                    label: sum(1 for item in req_list if isinstance(item, dict) and item.get('state') == key)
                    for label, key in (('queued', 'queued'), ('running', 'running'), ('completed', 'complete'), ('failed', 'failed'))
                }
                inst = st.get('instance') if isinstance(st.get('instance'), dict) else {}
                res['status'] = {
                    'phase': st.get('phase'),
                    'revision': st.get('revision'),
                    'instance': {k: inst[k] for k in ('id', 'state', 'exhausted', 'result', 'last_error', 'configuration_error') if k in inst},
                }
                res['input_counts'] = compact_counts
                changed = True
            req_obj = res.get('request')
            if isinstance(req_obj, dict) and len(req_obj) > 6:
                res['request'] = {k: req_obj[k] for k in ('id', 'state', 'created_at', 'completed_at', 'error') if k in req_obj}
                changed = True
            out_obj = res.get('output')
            if out_obj is not None:
                raw_out = dbs.canonical(out_obj)
                if len(raw_out) > 8192:
                    if isinstance(out_obj, dict):
                        txt = out_obj.get('text') if isinstance(out_obj.get('text'), str) else None
                        if txt is not None:
                            res['output'] = {'type': out_obj.get('type', 'session.result'), 'text': txt[:8192], 'truncated': True}
                        else:
                            res['output'] = {'type': out_obj.get('type', 'session.result'), 'summary': raw_out[:8192], 'truncated': True}
                    else:
                        res['output'] = raw_out[:8192]
                    changed = True
            if changed:
                dbs.put(db, 'ephemera', job['id'], job)
                ephemera_compacted += 1

        file_keep_by_identity = {
            ident_id: window_by_identity.get(ident_id, set()) | active_delivery_events
            for ident_id in private_ids
        }

    for ident_id, keep_ids in file_keep_by_identity.items():
        ident_dir = context.identity_directory(root, private_identities[ident_id])
        events_dir = ident_dir / 'events'
        if events_dir.is_dir():
            for path in events_dir.glob('*.json'):
                if path.is_file() and path.stem not in keep_ids:
                    try:
                        path.unlink()
                        event_files_deleted += 1
                    except FileNotFoundError:
                        pass

    db_modified = (
        events_tombstoned
        + delivery_requests_scrubbed
        + ephemera_compacted
        + obligations_scrubbed
        + sources_scrubbed
    ) > 0
    if events_tombstoned + obligations_scrubbed + sources_scrubbed > 0:
        private_modified = True
    vacuumed = False
    if db_modified:
        import time as _time
        now_mono = _time.monotonic()
        last_vac = service.get('_last_nonprivate_vacuum_at', 0.0) if isinstance(service, dict) else 0.0
        if private_modified or (now_mono - last_vac >= 3600.0):
            _vacuum_and_checkpoint(root)
            vacuumed = True
            if isinstance(service, dict):
                service['_last_nonprivate_vacuum_at'] = now_mono
        else:
            with contextlib.closing(dbs.connect(root)) as conn:
                conn.execute('PRAGMA wal_checkpoint(PASSIVE)')
    with contextlib.suppress(Exception):
        import ctypes as _ctypes
        _ctypes.CDLL('libc.so.6').malloc_trim(0)

    return {
        'events_tombstoned': events_tombstoned,
        'delivery_requests_scrubbed': delivery_requests_scrubbed,
        'ephemera_compacted': ephemera_compacted,
        'event_files_deleted': event_files_deleted,
        'obligations_scrubbed': obligations_scrubbed,
        'sources_scrubbed': sources_scrubbed,
        'vacuumed': vacuumed,
    }
