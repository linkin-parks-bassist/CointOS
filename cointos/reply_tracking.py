"""Single authority for tracking handled status and reply-timeout escalation of received user messages."""
import contextlib
import json
from datetime import datetime
import time
from . import storage as dbs


KIND = 'telegram_reply_state'
DEFAULT_TIMEOUT_SECONDS = 180.0
DEFAULT_ESCALATION_KIND = 'user_message.unhandled'
LEGACY_ESCALATION_KIND = 'telegram.unhandled_messages'


def unhandled_message_ids(db, identity_id):
    """Return currently unhandled user message IDs (oldest first) for a persistent identity."""
    if not identity_id:
        return []
    rows = db.execute(
        "SELECT body FROM objects WHERE kind='telegram_reply_state' "
        "AND json_extract(body,'$.identity')=? AND json_extract(body,'$.handled_at') IS NULL",
        (identity_id,),
    ).fetchall()
    records = [json.loads(r[0]) for r in rows]
    records.sort(key=lambda rec: (float(rec.get('received_at') or 0.0), str(rec.get('message_id') or '')))
    return [rec['message_id'] for rec in records if rec.get('message_id') is not None]


def _now_iso(ts):
    return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec='seconds')


def telegram_message_id(event):
    """Extract the integer Telegram message_id from a bound telegram.message event, if applicable."""
    if event.get('type') != 'telegram.message':
        return None
    payload = event.get('payload')
    if not isinstance(payload, dict) or payload.get('route') != 'bound':
        return None
    message = payload.get('message')
    if not isinstance(message, dict):
        return None
    mid = message.get('message_id')
    if isinstance(mid, bool) or not isinstance(mid, int):
        return None
    return mid


def mailbox_channel(event):
    """Extract the mailbox:* channel address from an inbound agent.messages user event, if applicable."""
    if event.get('stream') != 'agent.messages' or event.get('type') != 'message.sent':
        return None
    pub = event.get('publisher')
    payload = event.get('payload')
    if isinstance(pub, str) and pub.startswith('mailbox:') and isinstance(payload, dict) and payload.get('reply_via') == pub:
        return pub
    return None


def is_tracked_user_message(event):
    """Return True if event is a user-chat message tracked by reply_tracking."""
    return telegram_message_id(event) is not None or mailbox_channel(event) is not None


def is_escalation_event(event):
    """Return True if event is a system unhandled-message escalation reminder."""
    if not isinstance(event, dict):
        return False
    if (event.get('stream') != 'agent.messages'
            or event.get('type') != 'message.sent'
            or event.get('publisher') != 'system'):
        return False
    payload = event.get('payload')
    return (isinstance(payload, dict)
            and payload.get('kind') in (DEFAULT_ESCALATION_KIND, LEGACY_ESCALATION_KIND))


def escalation_unhandled_items(event):
    """Return the referenced unhandled message item dicts carried by an escalation event."""
    if not is_escalation_event(event):
        return []
    raw = event.get('payload', {}).get('unhandled')
    if not isinstance(raw, list):
        return []
    return [
        item for item in raw
        if isinstance(item, dict) and (item.get('event_id') or item.get('message_id') is not None)
    ]


def _handled_state_for_items(db, identity_id, items):
    """Batch-load handled booleans from telegram_reply_state for escalation item dicts."""
    keys = []
    eids = []
    seen_keys = set()
    seen_eids = set()
    for item in items:
        mid = item.get('message_id')
        if mid is not None and not isinstance(mid, bool):
            key = f'{identity_id}:{mid}'
            if key not in seen_keys:
                seen_keys.add(key)
                keys.append(key)
        eid = item.get('event_id')
        if isinstance(eid, str) and eid and eid not in seen_eids:
            seen_eids.add(eid)
            eids.append(eid)
    by_eid = {}
    by_mid = {}
    for column, values in (('id', keys), ("json_extract(body,'$.event_id')", eids)):
        for offset in range(0, len(values), 400):
            batch = values[offset:offset + 400]
            marks = ','.join('?' for _ in batch)
            for (raw_body,) in db.execute(
                f"SELECT body FROM objects WHERE kind='telegram_reply_state' "
                f"AND {column} IN ({marks}) AND json_extract(body,'$.identity')=?",
                (*batch, identity_id),
            ):
                rec = json.loads(raw_body)
                handled = rec.get('handled_at') is not None
                if rec.get('event_id'):
                    by_eid[rec['event_id']] = handled
                if rec.get('message_id') is not None:
                    by_mid[rec['message_id']] = handled
    return by_eid, by_mid


def _items_all_handled(items, by_eid, by_mid):
    if not items:
        return False
    for item in items:
        eid = item.get('event_id')
        if isinstance(eid, str) and eid in by_eid:
            if not by_eid[eid]:
                return False
            continue
        mid = item.get('message_id')
        if mid is not None and not isinstance(mid, bool) and mid in by_mid:
            if not by_mid[mid]:
                return False
            continue
        return False
    return True


def escalation_resolved(db, identity_id, event):
    """Return True iff event is an escalation for identity_id whose referenced messages are all handled."""
    if not identity_id or not is_escalation_event(event):
        return False
    to = event.get('payload', {}).get('to')
    if to is not None and to != identity_id:
        return False
    items = escalation_unhandled_items(event)
    if not items:
        return False
    by_eid, by_mid = _handled_state_for_items(db, identity_id, items)
    return _items_all_handled(items, by_eid, by_mid)


def channel_label(record):
    """Return the human-readable channel label for a tracked reply record."""
    channel = record.get('channel') if isinstance(record, dict) else None
    return channel if isinstance(channel, str) and channel else 'telegram'


def format_unhandled_line(record, age_seconds):
    """Format one per-channel line for an unhandled-message escalation reminder."""
    mins = max(1, int(age_seconds) // 60)
    channel = channel_label(record)
    eid = record.get('event_id')
    if channel != 'telegram':
        return f'- {channel} message {eid} (unhandled for {mins}m)'
    mid = record.get('message_id')
    return f'- telegram message_id {mid} (event {eid}, unhandled for {mins}m)'


def reply_timeout_seconds(config):
    """Resolve reply timeout from reply_timeout_seconds, falling back to telegram_reply_timeout_seconds."""
    cfg = config if isinstance(config, dict) else {}
    if cfg.get('reply_timeout_seconds') is not None:
        return float(cfg['reply_timeout_seconds'])
    if cfg.get('telegram_reply_timeout_seconds') is not None:
        return float(cfg['telegram_reply_timeout_seconds'])
    return DEFAULT_TIMEOUT_SECONDS


def track_delivery(db, event, subscription):
    """Record a newly delivered user message (Telegram or mailbox:*) for a persistent identity."""
    if not isinstance(subscription, dict):
        return None
    if subscription.get('sink') or subscription.get('condition') or subscription.get('action') in ('spawn', 'respawn', 'emit'):
        return None
    if subscription.get('execution'):
        return None
    target = subscription.get('target')
    if not target or target.startswith('sink:') or target in ('__interactive__', '__standalone__'):
        return None
    mid = telegram_message_id(event)
    channel = None
    if mid is not None:
        key = f'{target}:{mid}'
    else:
        channel = mailbox_channel(event)
        if channel is None:
            return None
        mid = event['id']
        key = f'{target}:{mid}'
    existing = dbs.get(db, KIND, key)
    if existing is not None:
        return existing
    received_at = float(event.get('at') or time.time())
    record = {
        'id': key,
        'identity': target,
        'stream': event['stream'],
        'event_id': event['id'],
        'message_id': mid,
        'received_at': received_at,
        'handled_at': None,
        'escalated_at': None,
        'escalation_count': 0,
        'reply_event_id': None,
        **({'channel': channel} if channel else {}),
    }
    dbs.put(db, KIND, key, record)
    return record


def normalize_message_ids(raw):
    if not isinstance(raw, list) or not raw:
        raise ValueError('message_ids must be a non-empty list of message IDs or event IDs')
    normalized = []
    seen = set()
    for item in raw:
        if isinstance(item, bool):
            raise ValueError('message_ids entries must be integers or non-empty strings')
        if isinstance(item, int):
            val = item
        elif isinstance(item, str) and item.strip():
            s = item.strip()
            val = int(s) if s.isdigit() else s
        else:
            raise ValueError('message_ids entries must be integers or non-empty strings')
        if val not in seen:
            seen.add(val)
            normalized.append(val)
    return normalized


def event_flags(db, identity_id, events=None):
    """Look up handled flags only for messages and escalations the recipient will see."""
    if not identity_id:
        return {}
    if events is None:
        query = """SELECT json_extract(body,'$.event_id'),json_extract(body,'$.handled_at') IS NOT NULL
                   FROM objects WHERE kind='telegram_reply_state' AND json_extract(body,'$.identity')=?"""
        return {eid: {'handled': bool(handled)} for eid, handled in db.execute(query, (identity_id,)) if eid}

    ids = [
        e['id'] for e in events
        if e.get('id') and (
            e.get('type') == 'telegram.message'
            or (e.get('stream') == 'agent.messages' and e.get('type') == 'message.sent' and not is_escalation_event(e))
        )
    ]
    flags = {}
    for offset in range(0, len(ids), 400):
        batch = ids[offset:offset + 400]
        marks = ','.join('?' for _ in batch)
        query = (
            "SELECT json_extract(body,'$.event_id'),json_extract(body,'$.handled_at') IS NOT NULL "
            "FROM objects WHERE kind='telegram_reply_state' AND json_extract(body,'$.identity')=? "
            f"AND json_extract(body,'$.event_id') IN ({marks})"
        )
        for eid, handled in db.execute(query, (identity_id, *batch)):
            if eid:
                flags[eid] = {'handled': bool(handled)}

    escalations = [
        e for e in events
        if e.get('id') and is_escalation_event(e)
        and e.get('payload', {}).get('to') in (None, identity_id)
    ]
    if escalations:
        all_items = []
        esc_items = []
        for esc in escalations:
            items = escalation_unhandled_items(esc)
            if items:
                esc_items.append((esc['id'], items))
                all_items.extend(items)
        if all_items:
            by_eid, by_mid = _handled_state_for_items(db, identity_id, all_items)
            for esc_id, items in esc_items:
                flags[esc_id] = {'handled': _items_all_handled(items, by_eid, by_mid)}
    return flags


def _requested_records(db, identity_id, message_ids):
    keys = [f'{identity_id}:{item}' for item in message_ids if isinstance(item, int)]
    events = [item for item in message_ids if isinstance(item, str)]
    rows = []
    for column, values in [('id', keys), ("json_extract(body,'$.event_id')", events)]:
        if values:
            marks = ','.join('?' for _ in values)
            rows.extend(json.loads(r[0]) for r in db.execute(
                f"SELECT body FROM objects WHERE kind='telegram_reply_state' AND {column} IN ({marks}) "
                "AND json_extract(body,'$.identity')=?", (*values, identity_id)))
    return rows


def resolve_event_ids(db, identity_id, message_ids):
    """Resolve any matching CointOS event IDs for the given message_ids."""
    records = _requested_records(db, identity_id, message_ids)
    by_mid = {r['message_id']: r for r in records if r.get('message_id') is not None}
    by_eid = {r['event_id']: r for r in records if r.get('event_id')}
    out = []
    for item in message_ids:
        rec = by_mid.get(item) if isinstance(item, int) else by_eid.get(item)
        if rec and rec.get('event_id'):
            out.append(rec['event_id'])
        elif isinstance(item, str) and item.startswith('evt_'):
            out.append(item)
    return out


def validate_event_ids(db, identity_id, message_ids):
    """Ensure every evt_* string ID in message_ids refers to a real message for identity_id."""
    event_ids = [item for item in message_ids if isinstance(item, str)]
    if not event_ids:
        return
    # Verify actual presence in events so pre-fix phantom tombstones (message_id=None,
    # no corresponding event row) are never accepted as known IDs.
    existing_events = set()
    for offset in range(0, len(event_ids), 400):
        batch = event_ids[offset:offset + 400]
        marks = ','.join('?' for _ in batch)
        for row in db.execute(f"SELECT id FROM events WHERE id IN ({marks})", batch):
            existing_events.add(row[0])
    known = set()
    for rec in _requested_records(db, identity_id, event_ids):
        eid = rec.get('event_id')
        if eid and eid in existing_events and rec.get('message_id') is not None:
            known.add(eid)
    missing = [eid for eid in event_ids if eid not in known and eid in existing_events]
    if missing:
        for offset in range(0, len(missing), 400):
            batch = missing[offset:offset + 400]
            marks = ','.join('?' for _ in batch)
            for row in db.execute(
                f"SELECT id FROM events WHERE id IN ({marks}) AND stream='agent.messages' "
                "AND type='message.sent' AND json_extract(payload,'$.to')=?",
                (*batch, identity_id),
            ):
                known.add(row[0])
    unknown = [eid for eid in event_ids if eid not in known]
    if unknown:
        unhandled = [
            row[0] for row in db.execute(
                "SELECT json_extract(body,'$.event_id') FROM objects WHERE kind='telegram_reply_state' "
                "AND json_extract(body,'$.identity')=? AND json_extract(body,'$.handled_at') IS NULL "
                "AND json_extract(body,'$.event_id') IS NOT NULL "
                "ORDER BY json_extract(body,'$.received_at') ASC LIMIT 10",
                (identity_id,),
            )
            if row[0]
        ]
        hint = f'; currently unhandled: {", ".join(unhandled)}' if unhandled else ''
        raise ValueError(f'unknown message_id(s) for {identity_id}: {", ".join(unknown)}{hint}')


def mark_handled(db, identity_id, message_ids, *, reply_event_id=None, now=None):
    """Mark the given user message IDs or event IDs handled for identity_id."""
    validate_event_ids(db, identity_id, message_ids)
    ts = float(now if now is not None else time.time())
    records = _requested_records(db, identity_id, message_ids)
    by_mid = {r['message_id']: r for r in records if r.get('message_id') is not None}
    by_eid = {r['event_id']: r for r in records if r.get('event_id')}

    handled = []
    already_handled = []
    for item in message_ids:
        rec = by_mid.get(item) if isinstance(item, int) else by_eid.get(item)
        if rec is not None:
            if rec.get('handled_at') is not None:
                already_handled.append(item)
                continue
            rec['handled_at'] = ts
            if reply_event_id:
                rec['reply_event_id'] = reply_event_id
            dbs.put(db, KIND, rec['id'], rec)
            handled.append(item)
        else:
            # Record a handled tombstone so duplicate or proactive calls remain idempotent.
            key = f'{identity_id}:{item}'
            is_event_id = isinstance(item, str) and item.startswith('evt_')
            rec = {
                'id': key,
                'identity': identity_id,
                'stream': 'agent.messages' if is_event_id else f'telegram.{identity_id}.inbox',
                'event_id': item if is_event_id else None,
                'message_id': item if isinstance(item, int) else None,
                'received_at': ts,
                'handled_at': ts,
                'escalated_at': None,
                'escalation_count': 0,
                'reply_event_id': reply_event_id,
            }
            dbs.put(db, KIND, key, rec)
            handled.append(item)
    return {'handled': handled, 'already_handled': already_handled}


def check_unhandled(service, publish_fn, *, now=None, kind=DEFAULT_ESCALATION_KIND):
    """Emit one escalation event per active identity with user messages unhandled past timeout."""
    timeout = reply_timeout_seconds(service.get('config'))
    ts = float(now if now is not None else time.time())
    due_by_identity = {}
    recent_esc_by_identity = {}
    with contextlib.closing(dbs.reader(service['root'])) as db:
        rows = db.execute(
            "SELECT r.body FROM objects r JOIN objects i ON i.kind='identities' "
            "AND i.id=json_extract(r.body,'$.identity') WHERE r.kind='telegram_reply_state' "
            "AND json_extract(r.body,'$.handled_at') IS NULL AND json_extract(i.body,'$.state')='active'")
        for row in rows:
            rec = json.loads(row[0])
            ident_id = rec['identity']
            last_esc = rec.get('escalated_at')
            if last_esc is not None:
                prev = recent_esc_by_identity.get(ident_id)
                if prev is None or float(last_esc) > prev:
                    recent_esc_by_identity[ident_id] = float(last_esc)
            age = ts - float(rec.get('received_at') or ts)
            if age < timeout:
                continue
            if last_esc is not None and (ts - float(last_esc)) < timeout:
                continue
            due_by_identity.setdefault(ident_id, []).append((rec, int(age)))
    # Enforce per-identity cooldown so a burst of user messages never emits
    # rapid-fire back-to-back unhandled reminders seconds apart.
    for ident_id in list(due_by_identity):
        last_ident_esc = recent_esc_by_identity.get(ident_id)
        if last_ident_esc is not None and (ts - last_ident_esc) < timeout:
            del due_by_identity[ident_id]

    emitted = []
    for ident_id, items in due_by_identity.items():
        with contextlib.closing(dbs.reader(service['root'])) as db:
            live_items = []
            for rec, age in items:
                fresh = dbs.get(db, KIND, rec['id'])
                if fresh and fresh.get('handled_at') is None:
                    live_items.append((fresh, age))
        if not live_items:
            continue
        items = live_items
        items.sort(key=lambda pair: (pair[0].get('received_at', 0.0), str(pair[0].get('message_id') or '')))
        summary_items = []
        lines = []
        for rec, age in items:
            mid = rec.get('message_id')
            eid = rec.get('event_id')
            summary_items.append({
                'channel': channel_label(rec),
                'message_id': mid,
                'event_id': eid,
                'age_seconds': age,
                'received_at': _now_iso(rec['received_at']),
            })
            lines.append(format_unhandled_line(rec, age))
        by_channel = {}
        for rec, _ in items:
            if rec.get('message_id') is not None:
                by_channel.setdefault(channel_label(rec), []).append(rec['message_id'])
        if len(by_channel) > 1:
            hint_lines = [
                f'  - {chan}: reply(message_ids={mids}, text="...")'
                for chan, mids in by_channel.items()
            ]
            action_hint = (
                'Inspect with read_event if needed, then reply to each channel separately:\n'
                + '\n'.join(hint_lines)
            )
        else:
            ids_hint = next(iter(by_channel.values()), [])
            action_hint = (
                f'Inspect with read_event if needed, then call reply(message_ids={ids_hint}, text="...") '
                'to reply and mark them handled.'
            )
        text = (
            'Unhandled user message(s) exceeded the reply timeout:\n'
            + '\n'.join(lines)
            + '\n' + action_hint
        )
        event = publish_fn(
            service,
            {
                'stream': 'agent.messages',
                'type': 'message.sent',
                'payload': {
                    'to': ident_id,
                    'kind': kind,
                    'unhandled': summary_items,
                    'text': text,
                },
            },
            'system',
        )
        with dbs.transaction(service['root']) as db:
            for rec, _ in items:
                fresh = dbs.get(db, KIND, rec['id'])
                if fresh and fresh.get('handled_at') is None:
                    fresh['escalated_at'] = ts
                    fresh['escalation_count'] = int(fresh.get('escalation_count', 0)) + 1
                    dbs.put(db, KIND, fresh['id'], fresh)
        emitted.append(event)
    return emitted
