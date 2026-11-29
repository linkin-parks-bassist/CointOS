"""One locality and provider-trust rule for publication, addressed routing, delivery and event reads."""
from . import storage as dbs, grants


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
    if label is not None and label.get('allowed_providers') is not None:
        return list(label['allowed_providers'])
    stream = dbs.get(db, 'streams', event['stream']) or {}
    actor = dbs.get(db, 'actors', event['publisher'])
    owner = dbs.get(db, 'identities', (actor or {}).get('identity', event['publisher'])) or {}
    job = dbs.get(db, 'ephemera', event['publisher']) if actor and actor.get('ephemeral') else None
    station_id = (job or owner).get('station')
    station = dbs.get(db, 'stations', station_id) if station_id else {}
    for src in (stream, owner, station or {}):
        if src.get('allowed_providers') is not None:
            return list(src['allowed_providers'])
    return None


def local_event(db, event):
    label = dbs.get(db, 'event_labels', event['id'])
    if label is not None:
        return bool(label.get('local_only'))
    stream = dbs.get(db, 'streams', event['stream']) or {}
    actor = dbs.get(db, 'actors', event['publisher'])
    owner = dbs.get(db, 'identities', (actor or {}).get('identity', event['publisher'])) or {}
    job = dbs.get(db, 'ephemera', event['publisher']) if actor and actor.get('ephemeral') else None
    station_id = (job or owner).get('station')
    station = dbs.get(db, 'stations', station_id) if station_id else {}
    return bool(stream.get('local_only') or owner.get('local_only') or owner.get('disclosure_local_only') or (station or {}).get('local_only'))


def readable(db, event, location, provider=None):
    if location == 'local':
        return True
    allowed = event_allowed_providers(db, event)
    if allowed is not None:
        return bool(provider and provider in allowed)
    return not local_event(db, event)


def require_route(db, event, target, execution=None):
    identity = dbs.require(db, 'identities', target)
    loc = execution_location(db, identity, execution)
    prov = execution_provider(db, identity, execution)
    if not readable(db, event, loc, prov):
        grants.validate_message(True, loc)
