"""The sole durable backend grant for each logical agent.

Stations and definitions supply creation defaults. Event disclosure labels describe
content; delivery, receipts and runtime reconciliation never change backend grants.
"""
import json

from . import storage as dbs


def key(agent):
    return agent.get('origin') or agent['id']


def set_policy(db, agent_id, providers):
    if providers is not None:
        if not isinstance(providers, (list, set, tuple)) or any(not isinstance(p, str) or not p.strip() for p in providers):
            raise ValueError('providers must be a list of provider names or null')
        providers = sorted(set(p.strip() for p in providers))
    return dbs.put(db, 'backend_policies', agent_id, {'id': agent_id, 'providers': providers})


def create(db, agent_id, providers):
    return dbs.get(db, 'backend_policies', agent_id) or set_policy(db, agent_id, providers)



def create_child(db, agent_id, parent):
    """Read inheritance inside the same transaction that admits the child."""
    existing = dbs.get(db, 'backend_policies', agent_id)
    if existing:
        return existing
    policy = dbs.require(db, 'backend_policies', key(parent))
    return create(db, agent_id, policy['providers'])

def bind(db, agent):
    """Materialize the canonical grant for pure policy functions, never persist it."""
    policy = dbs.require(db, 'backend_policies', key(agent))
    return {**{k: v for k, v in agent.items() if k not in ('allowed_providers', 'local_only', 'disclosure_local_only')},
            'allowed_providers': policy['providers']}



def _inherited_policy(db, agent):
    if agent.get('standalone') or agent.get('driver') == 'external':
        return None
    parent_id = agent.get('parent_job') or agent.get('parent')
    if not parent_id:
        return None
    parent = dbs.get(db, 'ephemera', parent_id) if agent.get('parent_job') else None
    return dbs.get(db, 'backend_policies', key(parent) if parent else parent_id)

CONFIG_COPY_KEYS = ('allowed_providers', 'local_only', 'disclosure_local_only')


def _strip_config_copies(root, identity):
    """Keep the materialized agent.json free of grant copies the definition drops.

    Delivery compares the recorded definition with agent.json, so a leftover copy
    marked every delivery as an on-disk binding change and retained it forever.
    """
    from . import context
    try:
        path = context.identity_directory(root, identity) / 'agent.json'
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(value, dict) or not any(key in value for key in CONFIG_COPY_KEYS):
        return
    for key in CONFIG_COPY_KEYS:
        value.pop(key, None)
    context.atomic(path, json.dumps(value, indent=2) + '\n')


def migrate(root):
    """Consume old copies once; explicit identity declarations beat event taint.

    Existing canonical policies always win on replay. Stale snapshots cannot
    override them on restart, rebind, renewal or child continuation.
    """
    identities = []
    with dbs.transaction(root) as db:
        for kind in ('identities', 'ephemera'):
            for agent in dbs.objects(db, kind):
                definition = agent.get('definition') or {}
                options = agent.get('options') or {}
                station = dbs.get(db, 'stations', agent.get('station')) or {}
                if kind == 'identities':
                    providers = definition.get('allowed_providers', agent.get('allowed_providers', station.get('allowed_providers')))
                else:
                    inherited = _inherited_policy(db, agent)
                    providers = inherited['providers'] if inherited else agent.get('allowed_providers', options.get('allowed_providers', station.get('allowed_providers')))
                create(db, key(agent), providers)
                agent.pop('allowed_providers', None)
                definition.pop('allowed_providers', None)
                options.pop('allowed_providers', None)
                dbs.put(db, kind, agent['id'], agent)
                if kind == 'identities':
                    identities.append(agent)
    for agent in identities:
        _strip_config_copies(root, agent)


def prepare_record(db, kind, agent):
    """Storage ingress consumes initial declarations and discards stale grant copies.

    Updating any other part of an agent cannot write or reset its backend policy.
    """
    from .spawning import normalize_providers
    agent = normalize_providers(agent)
    definition = normalize_providers(agent.get('definition') or {})
    options = dict(agent.get('options') or {})
    station = dbs.get(db, 'stations', agent.get('station')) or {}
    if kind == 'identities':
        initial = definition.get('allowed_providers', agent.get('allowed_providers', station.get('allowed_providers')))
    else:
        parent_policy = _inherited_policy(db, agent)
        initial = (parent_policy['providers'] if parent_policy else
                   agent.get('allowed_providers', options.get('allowed_providers', station.get('allowed_providers'))))
    create(db, key(agent), initial)
    agent.pop('allowed_providers', None)
    if 'definition' in agent:
        definition.pop('allowed_providers', None)
        agent['definition'] = definition
    if 'options' in agent:
        options.pop('allowed_providers', None)
        if isinstance(options.get('station'), dict):
            options['station'] = {k: v for k, v in options['station'].items()
                                  if k not in ('allowed_providers', 'local_only', 'disclosure_local_only')}
        agent['options'] = options
    return agent
