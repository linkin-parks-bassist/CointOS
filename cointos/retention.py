"""Retention and privacy pruning for upper-layer durable state."""
import contextlib
import json
import sqlite3
import time
from pathlib import Path
from . import context, storage as dbs

TOMBSTONE = {'content_retained': False}
ACTIVE_DELIVERY_STATUSES = frozenset({'pending', 'admitting', 'sending', 'uncertain', 'evaluating'})
FINISHED_OBLIGATION_STATES = frozenset({
    'completed', 'complete', 'finished', 'done',
    'cancelled', 'canceled', 'closed', 'expired', 'failed', 'retired',
})
RECURRING_TIMER_KEYS = ('every_seconds', 'cron', 'daily')
TERMINAL_EPHEMERAL_STATES = frozenset({'complete', 'failed', 'deleted', 'cancelled', 'stopped'})
FINISHED_TIMER_GRACE_SECONDS = 86400.0


def _subscription_ephemeral_id(sub, known_ephemera):
    """Return the ephemeral ID owned/tracked by `sub`, or None."""
    if not isinstance(sub, dict):
        return None
    for key in ('target', 'execution'):
        val = sub.get(key)
        if isinstance(val, str) and val in known_ephemera:
            return val
    sub_id = sub.get('id') or ''
    for prefix in ('messages.', 'exhaustion.', 'job.lifecycle.'):
        if sub_id.startswith(prefix):
            cand = sub_id[len(prefix):]
            if cand in known_ephemera:
                return cand
    stream = sub.get('stream') or ''
    if stream.startswith('agent.lifecycle.'):
        cand = stream[len('agent.lifecycle.'):]
        if cand in known_ephemera:
            return cand
    eq = sub.get('equals')
    if isinstance(eq, dict):
        cand = eq.get('payload.job') or eq.get('job')
        if isinstance(cand, str) and cand in known_ephemera:
            return cand
    return None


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


def _connect_readonly(root):
    """Open the events database for reads without taking the write lock."""
    path = (Path(root) / 'events.sqlite3').resolve()
    db = None
    try:
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
        db.execute('PRAGMA schema_version').fetchone()
    except sqlite3.Error:
        # A WAL database whose -shm cannot be created refuses read-only mode.
        if db is not None:
            db.close()
        db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)
        db.execute('PRAGMA query_only=ON')
    db.row_factory = sqlite3.Row
    return db


def _free_pages(root):
    with contextlib.closing(_connect_readonly(root)) as db:
        freelist = db.execute('PRAGMA freelist_count').fetchone()[0]
        total = db.execute('PRAGMA page_count').fetchone()[0]
    return freelist, total


def _should_reclaim_space(root):
    """Reclaim only when enough free pages make a VACUUM worth a stall."""
    try:
        freelist, total = _free_pages(root)
    except sqlite3.Error:
        return False
    return total > 0 and freelist >= 1000 and freelist * 10 >= total


def _compact_ephemera(job):
    """Shrink one finished ephemera result in place. Returns True when changed."""
    res = job.get('result')
    if not isinstance(res, dict):
        return False
    before = dbs.canonical(res)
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
    req_obj = res.get('request')
    if isinstance(req_obj, dict) and len(req_obj) > 6:
        res['request'] = {k: req_obj[k] for k in ('id', 'state', 'created_at', 'completed_at', 'error') if k in req_obj}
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
    return dbs.canonical(res) != before


def _plan_origin(item):
    """Resolve one ephemera job's origin the way ``job.get('origin', job['id'])`` did."""
    return item['id'] if item['origin_missing'] else item['origin']


def _private_candidates(db, meta, protected, cache, root):
    """Only new events, newly delivered IDs and released windows need classification.

    Event content is immutable except for terminal redaction and deletion. Never
    cache payloads. A change of ownership, policy, or database invalidates the
    entire classification. Apply still checks live ownership and deliveries.
    """
    if not meta:
        cache.clear()
        return []
    scope = {k: [policy, sorted(executions), sorted(jobs), sorted(origins)]
             for k, (policy, executions, jobs, origins, _) in meta.items()}
    stat = (Path(root) / 'events.sqlite3').stat()
    signature = (stat.st_dev, stat.st_ino, dbs.digest(scope))
    last = db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
    delivered = set().union(*(v[-1] for v in meta.values()))
    after = cache.get('seq', 0)
    if cache.get('scope') != signature or after > last:
        after = 0
    revisit = set()
    if after:
        revisit = (cache['protected'] - protected) | cache['retry'] | (delivered - cache['delivered'])
    candidates = dbs.events(db, after=after)
    for chunk in _chunks(list(revisit - protected)):
        marks = ','.join('?' for _ in chunk)
        candidates.extend(dbs.event(row) for row in db.execute(
            f'SELECT * FROM events WHERE id IN ({marks}) AND seq<=?', (*chunk, after)))
    cache.update(scope=signature, seq=last, protected=protected, delivered=delivered)
    return candidates


def _plan(root, completed, event_cache=None):
    """Read-only pass that decides what pruning would remove.

    Runs entirely outside the write transaction so the event loop's synchronous
    writes are never blocked behind a retention scan.
    """
    with contextlib.closing(_connect_readonly(root)) as db:
        db.execute('BEGIN')
        try:
            identities = dbs.objects(db, 'identities')
            private_identities = {item['id']: item for item in identities if _is_private(item)}
            private_ids = set(private_identities)
            actors = dbs.objects(db, 'actors')
            ephemera = []
            ephemera_updates = []
            ephemera_history_scrubs = []
            # Stream terminal results for compaction in the same pass as window
            # ownership. Retain only metadata and changed rows.
            for ident, parent, origin, origin_type, successor, state, raw, scrub in db.execute("""
                    SELECT id, json_extract(body,'$.parent'), json_extract(body,'$.origin'),
                        json_type(body,'$.origin'), json_extract(body,'$.successor'),
                        json_extract(body,'$.state'),
                        CASE WHEN json_extract(body,'$.state') IN ('complete','failed','deleted','cancelled','stopped')
                            AND json_type(body,'$.result')='object' THEN body END,
                        json_type(body,'$.history') IS NOT NULL AND
                            (json_extract(body,'$.instance_created')=1 OR
                             json_extract(body,'$.state') IN ('complete','failed','deleted','cancelled','stopped'))
                    FROM objects WHERE kind='ephemera' AND json_valid(body)"""):
                ephemera.append(dict(id=ident, parent=parent, origin=origin,
                                     origin_missing=origin_type is None, successor=successor, state=state))
                if scrub:
                    ephemera_history_scrubs.append(ident)
                if raw:
                    job = json.loads(raw)
                    if _compact_ephemera(job):
                        ephemera_updates.append({'id': ident, 'old': raw, 'new': dbs.canonical(job)})
            subscriptions = dbs.objects(db, 'subscriptions')
            obligations = dbs.objects(db, 'obligations')
            sources = dbs.objects(db, 'sources')
            # Closed deliveries matter only for ownership by a private identity.
            # Acknowledgements with outstanding work have their own sparse index.
            # Read request IDs from the sparse expression index. Do not load
            # serialized context packets until there is evidence to scrub them.
            delivery_rows = db.execute("""
                WITH work AS (
                    SELECT rowid AS rid,0 AS attached,NULL AS req FROM deliveries
                    WHERE status IN ('pending','admitting','sending','uncertain','evaluating')
                    UNION ALL
                    SELECT rowid,1,CASE WHEN json_valid(request) AND substr(request,1,1)='{'
                        THEN json_extract(request,'$.id') ELSE request END
                    FROM deliveries INDEXED BY idx_delivery_request_id WHERE request IS NOT NULL
                    UNION ALL
                    SELECT d2.rowid,0,NULL FROM delivery_acks a2 JOIN deliveries d2 ON d2.id=a2.delivery
                    WHERE a2.ack_required=1 AND a2.acked_at IS NULL)
                SELECT d.id,d.event,d.status,work.attached,work.req,a.ack_required,a.acked_at
                FROM work JOIN deliveries d ON d.rowid=work.rid LEFT JOIN delivery_acks a ON a.delivery=d.id
                """)
            all_events = None

            window_by_identity = {item['id']: _window_events(root, item) for item in identities}
            for identity in identities:
                if window_by_identity[identity['id']] is None:
                    policies = _event_history_policies(root, identity)
                    if all_events is None and (policies or _is_private(identity)):
                        all_events = dbs.events(db)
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

            delivered_to = {
                target: {row[0] for row in db.execute('SELECT event FROM deliveries WHERE target=?', (target,))}
                for target in private_ids
            }
            active_delivery_events = set()
            delivery_scrubs = []
            scrub_ids = []
            for delivery_id, event_id, status, attached, req_id, required, acked in delivery_rows:
                if status in ACTIVE_DELIVERY_STATUSES or (status == 'accepted' and required and acked is None):
                    active_delivery_events.add(event_id)
                elif attached:
                    if status == 'accepted' and req_id not in completed:
                        active_delivery_events.add(event_id)
                    else:
                        scrub_ids.append(delivery_id)
            for batch in _chunks(scrub_ids):
                marks = ','.join('?' for _ in batch)
                for key, raw in db.execute(f'SELECT id,request FROM deliveries WHERE id IN ({marks})', batch):
                    delivery_scrubs.append({'id': key, 'request': raw})

            for ident_id in private_ids:
                keep_ids = window_by_identity.get(ident_id)
                if not keep_ids:
                    continue
                # Retain outbound user-chat replies (mailbox.* / user.messages) on the same
                # rolling window as inbound messages. Outbound replies do not trigger
                # context.packet() or create delivery rows, so without this floor they would
                # be tombstoned before the next inbound event updates window.json.
                min_seq = None
                for chunk in _chunks(list(keep_ids)):
                    marks = ','.join('?' for _ in chunk)
                    row = db.execute(f'SELECT MIN(seq) FROM events WHERE id IN ({marks})', chunk).fetchone()
                    if row and row[0] is not None:
                        min_seq = row[0] if min_seq is None else min(min_seq, row[0])
                if min_seq is not None:
                    for row in db.execute(
                        "SELECT id FROM events WHERE (stream LIKE 'mailbox.%' OR stream='user.messages') "
                        "AND publisher=? AND type='message.sent' AND seq>=?",
                        (ident_id, min_seq),
                    ):
                        keep_ids.add(row[0])

            global_keep_events = set(active_delivery_events)
            for keep_ids in window_by_identity.values():
                global_keep_events.update(keep_ids)
            active_origins = {
                _plan_origin(job)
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
                    _plan_origin(job) for job in ephemera if job.get('parent') == ident_id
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

            sources_with_active_deliveries = set()
            for chunk in _chunks(list(active_delivery_events)):
                marks = ','.join('?' for _ in chunk)
                sources_with_active_deliveries.update(
                    row[0][7:] for row in db.execute(
                        f"SELECT publisher FROM events WHERE id IN ({marks}) AND publisher GLOB 'source:*'", chunk))
            if all_events is None:
                event_cache = {} if event_cache is None else event_cache
                all_events = _private_candidates(db, identity_meta, global_keep_events, event_cache, root)
            elif event_cache is not None:
                event_cache.clear()
            event_tombstones = []
            for event in all_events:
                if event['id'] in active_delivery_events:
                    continue
                if event['id'] in global_keep_events:
                    continue
                if event['payload'] == TOMBSTONE:
                    continue
                owners = [
                    ident_id for ident_id, meta in identity_meta.items()
                    if _owned_by_identity(event, ident_id, *meta)
                ]
                if owners:
                    event_tombstones.append({'id': event['id'], 'owners': owners})

            if event_cache is not None:
                event_cache['retry'] = {item['id'] for item in event_tombstones}
            respawn_scrubs = []
            if private_ids and completed:
                private_executions = {a['execution'] for a in actors if a.get('identity') in private_ids}
                for ident, execution, request in db.execute("""
                        SELECT id,json_extract(body,'$.execution'),json_extract(body,'$.input.id')
                        FROM objects WHERE kind='respawns' AND json_extract(body,'$.state')='accepted'
                        AND json_type(body,'$.input')='object'"""):
                    if execution in private_executions and request in completed:
                        respawn_scrubs.append(ident)

            obligation_scrubs = []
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
                    obligation_scrubs.append(ob_id)

            cursors = {row[0]: json.loads(row[1]) for row in db.execute("""
                SELECT c.id,c.body FROM objects s JOIN objects c ON c.kind='cursors' AND c.id=s.id
                WHERE s.kind='sources' AND json_extract(s.body,'$.kind')='timer' AND json_valid(c.body)""")}
            source_scrubs = []
            for source in sources:
                if source.get('kind') != 'timer':
                    continue
                if 'message' not in source:
                    continue
                if any(key in source for key in RECURRING_TIMER_KEYS):
                    continue
                if not _source_belongs_to_private(source, private_ids, subscriptions):
                    continue
                cursor = cursors.get(source['id'])
                if not (isinstance(cursor, dict) and cursor.get('finished') is True):
                    continue
                if source['id'] in sources_with_active_deliveries:
                    continue
                source_scrubs.append(source['id'])

            probe_cutoff = time.time() - 86400.0
            probe_delete_seqs = [
                row[0] for row in db.execute(
                    "SELECT seq FROM events INDEXED BY idx_old_probes WHERE stream='system.health.probe' AND type='health.probe' "
                    "AND at<? ORDER BY seq LIMIT 2000",
                    (probe_cutoff,),
                )
            ]

            now = time.time()
            terminal_ephemera = {
                job['id'] for job in ephemera if job.get('state') in TERMINAL_EPHEMERAL_STATES
            }
            live_subscribed_streams = {
                sub.get('stream')
                for sub in subscriptions
                if sub.get('enabled', True)
                and sub.get('target') not in terminal_ephemera
                and sub.get('stream')
            }
            orphan_source_disables = []
            finished_timer_disables = []
            for src in sources:
                if not src.get('enabled', True):
                    continue
                owner = src.get('owner') or src.get('created_by')
                if owner in terminal_ephemera and src.get('stream') not in live_subscribed_streams:
                    orphan_source_disables.append(src['id'])
                    continue
                if src.get('kind') == 'timer' and not any(k in src for k in RECURRING_TIMER_KEYS):
                    cur = cursors.get(src['id'])
                    if (
                        isinstance(cur, dict)
                        and cur.get('finished') is True
                        and isinstance(cur.get('next'), (int, float))
                        and (now - float(cur['next'])) >= FINISHED_TIMER_GRACE_SECONDS
                    ):
                        finished_timer_disables.append(src['id'])

            file_keep_by_identity = {
                ident_id: window_by_identity.get(ident_id, set()) | active_delivery_events
                for ident_id in private_ids
            }

            return {
                'private_identities': private_identities,
                'event_tombstones': event_tombstones,
                'delivery_scrubs': delivery_scrubs,
                'respawn_scrubs': respawn_scrubs,
                'obligation_scrubs': obligation_scrubs,
                'source_scrubs': source_scrubs,
                'ephemera_updates': ephemera_updates,
                'ephemera_history_scrubs': ephemera_history_scrubs,
                'probe_delete_seqs': probe_delete_seqs,
                'orphan_source_disables': orphan_source_disables,
                'finished_timer_disables': finished_timer_disables,
                'file_keep_by_identity': file_keep_by_identity,
            }
        finally:
            db.rollback()


def _chunks(items, size=400):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _delivery_active(status, request, ack_required, acked_at, completed):
    if status in ACTIVE_DELIVERY_STATUSES:
        return True
    if status == 'accepted' and ack_required and acked_at is None:
        return True
    if status == 'accepted' and request:
        req_id = _parse_request_id(request)
        return not (req_id is not None and req_id in completed)
    return False


def _active_source_ids(db, source_ids):
    """Source ids whose published events still have an active delivery.

    Run after this transaction has nulled completed request bodies, so any
    surviving accepted request means that delivery is still running.
    """
    statuses = sorted(ACTIVE_DELIVERY_STATUSES)
    status_ph = ','.join('?' * len(statuses))
    active = set()
    for chunk in _chunks([f'source:{sid}' for sid in source_ids]):
        placeholders = ','.join('?' * len(chunk))
        rows = db.execute(
            'SELECT DISTINCT e.publisher FROM events e JOIN deliveries d ON d.event=e.id '
            'LEFT JOIN delivery_acks a ON a.delivery=d.id '
            f'WHERE e.publisher IN ({placeholders}) AND (d.status IN ({status_ph}) '
            "OR (d.status='accepted' AND a.ack_required=1 AND a.acked_at IS NULL) "
            "OR (d.status='accepted' AND d.request IS NOT NULL))",
            [*chunk, *statuses],
        )
        for row in rows:
            active.add(row[0][len('source:'):])
    return active


def _apply(root, plan, completed):
    """Apply the planned deltas inside one short write transaction.

    Active deliveries and finished/privacy state are re-read here, so a delivery
    or acknowledgement created after planning still protects its event.
    """
    counts = {
        'events_tombstoned': 0,
        'delivery_requests_scrubbed': 0,
        'ephemera_compacted': 0,
        'obligations_scrubbed': 0,
        'sources_scrubbed': 0,
    }
    private_modified = False
    private_ids = set()
    active_events = set()
    tombstone_json = dbs.canonical(TOMBSTONE)

    if not any(value for key, value in plan.items() if key not in ('private_identities', 'file_keep_by_identity')):
        with contextlib.closing(dbs.reader(root)) as db:
            private_ids = {i['id'] for i in dbs.objects(db, 'identities') if _is_private(i)}
        return counts, False, private_ids, active_events

    with dbs.transaction(root) as db:
        private_ids = {
            item['id'] for item in dbs.objects(db, 'identities') if _is_private(item)
        }

        # Only the events this pass would tombstone need a fresh delivery check.
        tombstone_ids = [item['id'] for item in plan['event_tombstones']]
        for chunk in _chunks(tombstone_ids):
            placeholders = ','.join('?' * len(chunk))
            rows = db.execute(
                'SELECT d.event, d.status, d.request, a.ack_required, a.acked_at '
                'FROM deliveries d LEFT JOIN delivery_acks a ON a.delivery=d.id '
                f'WHERE d.event IN ({placeholders})', chunk)
            for event_id, status, request, ack_required, acked_at in rows:
                if _delivery_active(status, request, ack_required, acked_at, completed):
                    active_events.add(event_id)

        planned_scrubs = {item['id']: item['request'] for item in plan['delivery_scrubs']}
        for chunk in _chunks(list(planned_scrubs)):
            placeholders = ','.join('?' * len(chunk))
            rows = db.execute(
                'SELECT d.id, d.target, d.status, d.request, a.ack_required, a.acked_at '
                'FROM deliveries d LEFT JOIN delivery_acks a ON a.delivery=d.id '
                f'WHERE d.id IN ({placeholders})', chunk)
            for delivery_id, target, status, request, ack_required, acked_at in rows:
                if planned_scrubs.get(delivery_id) != request:
                    continue
                if _delivery_active(status, request, ack_required, acked_at, completed):
                    continue
                changed = db.execute(
                    'UPDATE deliveries SET request=NULL WHERE id=? AND request=?',
                    (delivery_id, request),
                )
                if changed.rowcount:
                    counts['delivery_requests_scrubbed'] += 1
                    if target in private_ids:
                        private_modified = True

        planned_tombstones = {item['id']: item['owners'] for item in plan['event_tombstones']}
        for event_id, owners in planned_tombstones.items():
            if event_id in active_events:
                continue
            if not any(owner in private_ids for owner in owners):
                continue
            changed = db.execute(
                'UPDATE events SET payload=? WHERE id=? AND payload<>?',
                (tombstone_json, event_id, tombstone_json),
            )
            if changed.rowcount:
                db.execute("DELETE FROM objects WHERE kind='chat_request' AND id=?", (event_id,))
                counts['events_tombstoned'] += 1

        for respawn_id in plan['respawn_scrubs']:
            respawn = dbs.get(db, 'respawns', respawn_id)
            if not respawn:
                continue
            input_record = respawn.get('input')
            if respawn.get('state') != 'accepted' or not isinstance(input_record, dict):
                continue
            if input_record.get('id') not in completed:
                continue
            actor = dbs.get(db, 'actors', respawn.get('execution'))
            if not actor or actor.get('identity') not in private_ids:
                continue
            respawn.pop('input')
            respawn['input_retained'] = False
            dbs.put(db, 'respawns', respawn_id, respawn)
            counts['delivery_requests_scrubbed'] += 1

        for ob_id in plan['obligation_scrubs']:
            obligation = dbs.get(db, 'obligations', ob_id)
            if not obligation:
                continue
            owner = obligation.get('identity')
            if owner not in private_ids and not any(
                ob_id.startswith('obligation.' + ident_id + '.') for ident_id in private_ids
            ):
                continue
            if obligation.get('state') not in FINISHED_OBLIGATION_STATES:
                continue
            if 'instruction' not in obligation:
                continue
            obligation.pop('instruction')
            dbs.put(db, 'obligations', ob_id, obligation)
            counts['obligations_scrubbed'] += 1

        active_sources = _active_source_ids(db, plan['source_scrubs'])
        subscriptions = None
        for source_id in plan['source_scrubs']:
            source = dbs.get(db, 'sources', source_id)
            if not source or source.get('kind') != 'timer' or 'message' not in source:
                continue
            if any(key in source for key in RECURRING_TIMER_KEYS):
                continue
            cursor = dbs.get(db, 'cursors', source_id)
            if not (isinstance(cursor, dict) and cursor.get('finished') is True):
                continue
            if source_id in active_sources:
                continue
            if subscriptions is None:
                subscriptions = dbs.objects(db, 'subscriptions')
            if not _source_belongs_to_private(source, private_ids, subscriptions):
                continue
            source.pop('message')
            dbs.put(db, 'sources', source_id, source)
            counts['sources_scrubbed'] += 1

        updates = plan['ephemera_updates']
        if updates:
            cursor = db.executemany(
                "UPDATE objects SET body=? WHERE kind='ephemera' AND id=? AND body=?",
                [(item['new'], item['id'], item['old']) for item in updates],
            )
            counts['ephemera_compacted'] = max(cursor.rowcount, 0)

        history_scrubs = plan.get('ephemera_history_scrubs') or []
        if history_scrubs:
            scrubbed_hist = 0
            for chunk in _chunks(history_scrubs):
                placeholders = ','.join('?' * len(chunk))
                cur = db.execute(
                    f"UPDATE objects SET body=json_remove(body,'$.history') "
                    f"WHERE kind='ephemera' AND id IN ({placeholders}) "
                    f"AND json_type(body,'$.history') IS NOT NULL",
                    chunk,
                )
                scrubbed_hist += max(cur.rowcount, 0)
            counts['ephemera_compacted'] = counts.get('ephemera_compacted', 0) + scrubbed_hist

        probe_seqs = plan.get('probe_delete_seqs') or []
        if probe_seqs:
            deleted_probes = 0
            for chunk in _chunks(probe_seqs):
                placeholders = ','.join('?' * len(chunk))
                cur = db.execute(f'DELETE FROM events WHERE seq IN ({placeholders})', chunk)
                deleted_probes += max(cur.rowcount, 0)
            counts['health_probes_pruned'] = deleted_probes

        orphan_srcs = plan.get('orphan_source_disables') or []
        finished_timers = plan.get('finished_timer_disables') or []
        if orphan_srcs or finished_timers:
            cancelled_deliveries = 0
            disabled_sources = 0
            if orphan_srcs:
                # Recheck only owners and subscribers of the candidate streams.
                candidates = []
                for src_id in orphan_srcs:
                    src = dbs.get(db, 'sources', src_id)
                    if src and src.get('enabled', True):
                        candidates.append((src_id, src, src.get('owner') or src.get('created_by')))
                streams = {src.get('stream') for _, src, _ in candidates}
                subs = [sub for sub in (subscriptions if subscriptions is not None else dbs.objects(db, 'subscriptions'))
                        if sub.get('enabled', True) and sub.get('stream') and sub['stream'] in streams]
                targets = {sub.get('target') for sub in subs}
                targets.update(owner for _, _, owner in candidates)
                terminal = set()
                for chunk in _chunks(list(targets)):
                    marks = ','.join('?' * len(chunk))
                    terminal.update(eid for eid, state in db.execute(
                        "SELECT id,json_extract(body,'$.state') FROM objects "
                        f"WHERE kind='ephemera' AND id IN ({marks})", chunk
                    ) if state in TERMINAL_EPHEMERAL_STATES)
                live_streams = {sub['stream'] for sub in subs if sub.get('target') not in terminal}
                publishers = []
                for src_id, src, owner in candidates:
                    if owner not in terminal or src.get('stream') in live_streams:
                        continue
                    src['enabled'] = False
                    dbs.put(db, 'sources', src_id, src)
                    disabled_sources += 1
                    publishers.append('source:' + src_id)
                for chunk in _chunks(publishers):
                    marks = ','.join('?' * len(chunk))
                    cur = db.execute(
                        "UPDATE deliveries SET status='cancelled', error='pruned: orphaned source for terminal ephemeral' "
                        "WHERE status='pending' AND EXISTS "
                        f"(SELECT 1 FROM events WHERE id=deliveries.event AND publisher IN ({marks}))",
                        chunk,
                    )
                    cancelled_deliveries += max(cur.rowcount, 0)

            now = time.time()
            for src_id in finished_timers:
                src = dbs.get(db, 'sources', src_id)
                if not src or not src.get('enabled', True):
                    continue
                if src.get('kind') != 'timer' or any(k in src for k in RECURRING_TIMER_KEYS):
                    continue
                cur_obj = dbs.get(db, 'cursors', src_id)
                if (
                    isinstance(cur_obj, dict)
                    and cur_obj.get('finished') is True
                    and isinstance(cur_obj.get('next'), (int, float))
                    and (now - float(cur_obj['next'])) >= FINISHED_TIMER_GRACE_SECONDS
                ):
                    src['enabled'] = False
                    dbs.put(db, 'sources', src_id, src)
                    disabled_sources += 1

            if disabled_sources:
                counts['orphan_sources_disabled'] = disabled_sources
            if cancelled_deliveries:
                counts['orphan_deliveries_cancelled'] = cancelled_deliveries

    if counts['events_tombstoned']:
        from . import chat_media
        chat_media.collect(root)
    if counts['events_tombstoned'] + counts['obligations_scrubbed'] + counts['sources_scrubbed'] > 0:
        private_modified = True
    return counts, private_modified, private_ids, active_events


def prune(service, completed_requests=None):
    """Prune retained payloads and projections for private-profile identities.

    Returns metadata-only counts without exposing payloads or content.
    """
    root = Path(service['root']) if isinstance(service, dict) else Path(service)
    completed = set(completed_requests) if completed_requests is not None else set()

    # Publish a new watermark only after a complete successful planning pass.
    cache = dict(service.get('_retention_events', {})) if isinstance(service, dict) else {}
    plan = _plan(root, completed, cache)
    if isinstance(service, dict):
        service['_retention_events'] = cache
    if plan is None:
        return {
            'events_tombstoned': 0,
            'delivery_requests_scrubbed': 0,
            'event_files_deleted': 0,
            'obligations_scrubbed': 0,
            'sources_scrubbed': 0,
            'vacuumed': False,
        }

    counts, private_modified, private_ids, active_events = _apply(root, plan, completed)

    event_files_deleted = 0
    for ident_id, keep_ids in plan['file_keep_by_identity'].items():
        if ident_id not in private_ids:
            continue
        keep = keep_ids | active_events
        ident_dir = context.identity_directory(root, plan['private_identities'][ident_id])
        events_dir = ident_dir / 'events'
        if events_dir.is_dir():
            for path in events_dir.glob('*.json'):
                if path.is_file() and path.stem not in keep:
                    try:
                        path.unlink()
                        event_files_deleted += 1
                    except FileNotFoundError:
                        pass

    db_modified = sum(counts.values()) > 0
    vacuumed = False
    if private_modified:
        _vacuum_and_checkpoint(root)
        vacuumed = True
        if isinstance(service, dict):
            service['_last_nonprivate_vacuum_at'] = time.monotonic()
    elif db_modified:
        now_mono = time.monotonic()
        last_vac = service.get('_last_nonprivate_vacuum_at', 0.0) if isinstance(service, dict) else 0.0
        if now_mono - last_vac >= 3600.0 and _should_reclaim_space(root):
            _vacuum_and_checkpoint(root)
            vacuumed = True
            if isinstance(service, dict):
                service['_last_nonprivate_vacuum_at'] = now_mono
    if db_modified and not vacuumed:
        with contextlib.closing(dbs.connect(root)) as conn:
            conn.execute('PRAGMA wal_checkpoint(PASSIVE)')
    with contextlib.suppress(Exception):
        import ctypes as _ctypes
        _ctypes.CDLL('libc.so.6').malloc_trim(0)

    result = {
        'events_tombstoned': counts['events_tombstoned'],
        'delivery_requests_scrubbed': counts['delivery_requests_scrubbed'],
        'ephemera_compacted': counts['ephemera_compacted'],
        'event_files_deleted': event_files_deleted,
        'obligations_scrubbed': counts['obligations_scrubbed'],
        'sources_scrubbed': counts['sources_scrubbed'],
        'vacuumed': vacuumed,
    }
    if counts.get('health_probes_pruned'):
        result['health_probes_pruned'] = counts['health_probes_pruned']
    for key in ('orphan_sources_disabled', 'orphan_deliveries_cancelled'):
        if counts.get(key):
            result[key] = counts[key]
    return result

