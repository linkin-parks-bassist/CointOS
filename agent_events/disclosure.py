"""One locality rule for publication, addressed routing, delivery and event reads."""
from . import storage as dbs, grants


def execution_location(db, identity, execution=None):
    job=dbs.get(db,'ephemera',execution) if execution else None
    return job.get('backend_location',job.get('options',{}).get('backend_location','unknown')) if job else identity.get('backend_location','unknown')


def local_event(db,event):
    label=dbs.get(db,'event_labels',event['id'])
    if label is not None:return bool(label.get('local_only'))
    stream=dbs.get(db,'streams',event['stream']) or {}
    actor=dbs.get(db,'actors',event['publisher'])
    owner=dbs.get(db,'identities',(actor or {}).get('identity',event['publisher'])) or {}
    job=dbs.get(db,'ephemera',event['publisher']) if actor and actor.get('ephemeral') else None
    station=dbs.get(db,'stations',job['station']) if (job and job.get('station')) else {}
    return bool(stream.get('local_only') or owner.get('local_only') or owner.get('disclosure_local_only') or (station or {}).get('local_only'))


def readable(db,event,location):return not local_event(db,event) or location=='local'


def require_route(db,event,target,execution=None):
    identity=dbs.require(db,'identities',target)
    grants.validate_message(local_event(db,event),execution_location(db,identity,execution))
