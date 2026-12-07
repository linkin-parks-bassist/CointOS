"""One locality and provider-trust rule for publication, addressed routing, delivery and event reads."""
from . import storage as dbs, grants, spawning


def public_contacts(db):
    """Operator-owned addressed-report recipients, independent of sender trust."""
    stream = dbs.get(db, 'streams', 'agent.messages') or {}
    return {name for name in stream.get('public_contacts', [])
            if (dbs.get(db, 'identities', name) or {}).get('state') not in (None, 'deleted')}


def public_contact_reply(db, sender, target, reply_to):
    if sender not in public_contacts(db) or not reply_to:
        return False
    row = db.execute('SELECT * FROM events WHERE id=?', (reply_to,)).fetchone()
    if row is None:
        return False
    event = dbs.event(row)
    return (event['stream'] == 'agent.messages' and event['type'] == 'message.sent'
            and event['publisher'] == target and event['payload'].get('to') == sender)


def public_contact_message(db, stream, kind, payload):
    # Only explicitly authored addressed text is released. Unrelated stream
    # events, attachments, copied context and sender history retain their labels.
    return (stream == 'agent.messages' and kind == 'message.sent' and isinstance(payload, dict)
            and payload.get('to') in public_contacts(db) and isinstance(payload.get('text'), str)
            and set(payload) <= {'to', 'text', 'reply_to', 'from_name'})


def execution_location(db, identity, execution=None):
    job = dbs.get(db, 'ephemera', execution) if execution else None
    return job.get('backend_location', job.get('options', {}).get('backend_location', 'unknown')) if job else identity.get('backend_location', 'unknown')


def execution_provider(db, identity, execution=None):
    if execution_location(db, identity, execution) == 'local':
        return 'local'
    job = dbs.get(db, 'ephemera', execution) if execution else None
    source = job or identity or {}
    if source.get('provider'):
        return source['provider']
    backend = source.get('backend') or source.get('options', {}).get('backend') or ''
    if isinstance(backend, str) and '/' in backend:
        return backend.split('/', 1)[0]
    return None


def event_allowed_providers(db, event):
    label = dbs.get(db, 'event_labels', event['id'])
    if label is not None:
        return spawning.intersect_allowed_providers(label)
    stream = dbs.get(db, 'streams', event['stream']) or {}
    actor = dbs.get(db, 'actors', event['publisher'])
    owner = dbs.get(db, 'identities', (actor or {}).get('identity', event['publisher'])) or {}
    job = dbs.get(db, 'ephemera', event['publisher']) if actor and actor.get('ephemeral') else None
    station_id = (job or owner).get('station')
    station = dbs.get(db, 'stations', station_id) if station_id else {}
    return spawning.intersect_allowed_providers(stream, owner, station or {})


def local_event(db, event):
    allowed = event_allowed_providers(db, event)
    return allowed is not None and set(allowed) <= {'local'}


def readable(db, event, location, provider=None):
    if location == 'local':
        return True
    allowed = event_allowed_providers(db, event)
    return spawning.provider_permitted(location, provider, allowed)


def require_route(db, event, target, execution=None):
    identity = {'id': target, 'backend_location': 'hosted'} if target in ('__interactive__', '__standalone__') else dbs.require(db, 'identities', target)
    loc = execution_location(db, identity, execution)
    prov = execution_provider(db, identity, execution)
    if not readable(db, event, loc, prov):
        grants.validate_message(True, loc)


def preserve_inbox_providers(db, recipient, message_providers):
    """A sender may not silently remove explicitly configured station providers."""
    station = dbs.get(db, 'stations', recipient.get('station')) or {}
    if station.get('allowed_providers') is None:
        return
    current = spawning.effective_allowed_providers(recipient, station)
    if current - set(message_providers):
        raise ValueError('message not delivered: its disclosure label would narrow the recipient station provider allowance')
