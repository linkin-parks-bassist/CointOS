"""Immediate job parentage, distinct from the owning persistent identity."""
from . import storage as dbs, lifecycle, context, spawning


def owns(actor, child, db):
    if child['parent'] != actor['identity']:
        return False
    if not actor['ephemeral']:
        return True
    parent_job_id = child.get('parent_job')
    if not parent_job_id:
        return False
    parent = dbs.require(db, 'ephemera', actor['execution'])
    child_parent = dbs.get(db, 'ephemera', parent_job_id)
    child_parent_origin = child_parent.get('origin', child_parent['id']) if child_parent else parent_job_id
    return child_parent_origin == parent.get('origin', parent['id'])


def resolve(db, identity, parent_job=None):
    owner = dbs.require(db, 'identities', identity)
    stations = {item['id']: item for item in dbs.objects(db, 'stations')}
    if parent_job is None:
        return owner, stations, None
    job = lifecycle.current_job(db, dbs.require(db, 'ephemera', parent_job))
    if job['parent'] != identity:
        raise ValueError('parent job belongs to another identity')
    options = job['options']
    # Use the actual delegated station/tool ceiling, never the broader owner's,
    # while preserving live tightening of station locality and protected roots.
    live_station = stations.get(job['station'], {})
    delegated_station = spawning.normalize_providers(options['station'])
    eff_ap = spawning.intersect_allowed_providers(delegated_station, live_station)
    if eff_ap is not None:
        delegated_station['allowed_providers'] = eff_ap
    if live_station.get('forbidden_roots'):
        delegated_station['forbidden_roots'] = list(dict.fromkeys([*delegated_station.get('forbidden_roots', []), *live_station['forbidden_roots']]))
    stations[job['station']] = delegated_station
    definition = {key: options[key] for key in ('priority', 'weight', 'agent_tools') if key in options}
    definition['default_local_backend'] = owner['definition'].get('default_local_backend')
    parent = {**owner, 'station': job['station'], 'backend': job['backend'], 'definition': definition}
    return parent, stations, job


def directory(root, job, owner):
    if job.get('parent_job'):
        ancestors = job.get('ancestors')
        folder = ancestors[-1] if isinstance(ancestors, list) and len(ancestors) > 1 else job['parent_job']
        return root / 'ephemera' / folder
    return context.identity_directory(root, owner)


def chain(identity, job=None):
    return [*job.get('ancestors', [identity]), job.get('origin', job['id'])] if job else [identity]
