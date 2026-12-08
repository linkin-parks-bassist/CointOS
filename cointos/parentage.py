"""Immediate job parentage, distinct from the owning persistent identity."""
from pathlib import Path
from . import storage as dbs, lifecycle, context, spawning, backend_access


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
    stations = {item['id']: item for item in dbs.objects(db, 'stations')}
    if identity == '__interactive__':
        if parent_job is None:
            raise ValueError('interactive parent requires parent_job')
        job = lifecycle.current_job(db, dbs.require(db, 'ephemera', parent_job))
        if job.get('parent') != '__interactive__':
            raise ValueError('parent job belongs to another identity')
        if job.get('driver') == 'external':
            station_id = job.get('station')
            if not station_id:
                directory = job.get('directory', str(Path.home()))
                station_id = 'interactive_' + dbs.digest(directory)[:12]
            state = 'active' if job.get('state') in ('active', 'running', 'idle', 'queued', 'waiting') else job.get('state', 'stopped')
            parent = {
                'id': '__interactive__',
                'state': state,
                'station': station_id,
                'backend': job.get('backend'),
                'definition': {},
                'spawn_class': 'interactive',
            }
            parent.update(allowed_providers=backend_access.bind(db, job)['allowed_providers'])
            return parent, stations, job
        owner = {'id': '__interactive__', 'state': 'active', 'definition': {}}
    else:
        owner = backend_access.bind(db, dbs.require(db, 'identities', identity))
        if parent_job is None:
            return {**owner, 'spawn_class': 'ephemera'}, stations, None
        job = lifecycle.current_job(db, dbs.require(db, 'ephemera', parent_job))
        if job['parent'] != identity:
            raise ValueError('parent job belongs to another identity')
    options = job['options']
    # Tool and filesystem ceilings remain delegated; provider grants come only
    # from this logical job's canonical policy, including after continuation.
    live_station = stations.get(job['station'], {})
    delegated_station = {k: v for k, v in options['station'].items()
                         if k not in ('allowed_providers', 'local_only', 'disclosure_local_only')}
    if live_station.get('forbidden_roots'):
        delegated_station['forbidden_roots'] = list(dict.fromkeys([*delegated_station.get('forbidden_roots', []), *live_station['forbidden_roots']]))
    stations[job['station']] = delegated_station
    definition = {key: options[key] for key in ('priority', 'weight', 'agent_tools') if key in options}
    definition['default_local_backend'] = owner['definition'].get('default_local_backend')
    parent = {**owner, 'station': job['station'], 'backend': job['backend'], 'definition': definition}
    parent.update(allowed_providers=backend_access.bind(db, job)['allowed_providers'])
    return parent, stations, job


def directory(root, job, owner):
    if job.get('parent_job'):
        ancestors = job.get('ancestors')
        folder = ancestors[-1] if isinstance(ancestors, list) and len(ancestors) > 1 else job['parent_job']
        return root / 'ephemera' / folder
    return context.identity_directory(root, owner)


def chain(identity, job=None):
    return [*job.get('ancestors', [identity]), job.get('origin', job['id'])] if job else [identity]
