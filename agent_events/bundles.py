"""Portable identity/event bundles, staged before source activation."""
import contextlib
import json
import math
from pathlib import Path
import re
from . import context, storage as dbs, obligations


def _valid_name(value):
    return isinstance(value, str) and bool(re.fullmatch('[A-Za-z0-9_.-]+', value)) and value not in ('.', '..')


def validate(bundle, config, backends):
    if bundle.get('format') != 'agent-events.bundle.v1':
        raise ValueError('unsupported identity bundle format')
    identity, station = bundle['identity'], bundle['station']
    for value in (identity['id'], station['id']):
        if not _valid_name(value):
            raise ValueError('invalid bundle identity/station name')
    for extra in bundle.get('stations', []):
        if not isinstance(extra, dict) or not _valid_name(extra.get('id')):
            raise ValueError('invalid bundle station name')
        if not Path(extra['directory']).expanduser().is_dir():
            raise ValueError('bundle station directory is unavailable')
    streams = {item['id'] for item in bundle.get('streams', [])} | {'user.messages', 'agent.messages', 'agent.jobs'}
    sinks = {item['id'] for item in bundle.get('sinks', [])}
    source_ids = {item['id'] for item in bundle.get('sources', [])}
    if set(bundle.get('cursor_seeds', {})) - source_ids:
        raise ValueError('cursor seed must name a bundle source')
    history_ids = set()
    for item in bundle.get('history_events', []):
        if not all(isinstance(item.get(key), str) and item[key] for key in ('id', 'stream', 'type', 'publisher')):
            raise ValueError('invalid historical event identity')
        if item['id'] in history_ids:
            raise ValueError('historical event IDs must be unique')
        history_ids.add(item['id'])
        if item['stream'] not in streams or not isinstance(item.get('payload'), dict):
            raise ValueError('invalid historical event stream/payload')
        if isinstance(item.get('at'), bool) or not isinstance(item.get('at'), (int, float)) or not math.isfinite(item['at']):
            raise ValueError('invalid historical event timestamp')
    for item in bundle.get('subscriptions', []):
        if item['stream'] not in streams:
            raise ValueError('subscription refers to an absent stream')
        if bool(item.get('sink')) == bool(item.get('target')):
            raise ValueError('subscription must select exactly one target or sink')
        if item.get('sink') and item['sink'] not in sinks:
            raise ValueError('subscription sink is absent')
        if item.get('target') and item['target'] != identity['id']:
            raise ValueError('bundle cannot silently bind another identity')
    for item in bundle.get('sources', []):
        if item['stream'] not in streams:
            raise ValueError('source stream is absent')
    for item in bundle.get('sinks', []):
        if item.get('receipt_stream') and item['receipt_stream'] not in streams:
            raise ValueError('sink receipt stream is absent')

    if identity['station'] != station['id'] or identity['backend'] not in backends:
        raise ValueError('bundle station/backend binding is unavailable')
    if not Path(station['directory']).expanduser().is_dir():
        raise ValueError('bundle station directory is unavailable')
    from . import spawning
    if not spawning.backend_permitted(identity['backend'], backends[identity['backend']], allowed_providers=spawning.effective_allowed_providers(station)):
        raise ValueError('bundle requires local inference')
    context.policy(identity.get('event_history'))
    providers = config.get('tool_providers', {})
    for key in identity.get('tool_providers', []):
        if providers.get(key) != bundle.get('tool_providers', {}).get(key):
            raise ValueError('tool provider needs an explicit matching controller binding: ' + key)
    for source in bundle.get('sources', []):
        if source.get('enabled', False):
            raise ValueError('bundle sources must be staged disabled')
    return {
        'ready': True,
        'identity': identity['id'],
        'history_events': len(bundle.get('history_events', [])),
        'sources': [source['id'] for source in bundle.get('sources', [])],
        'automatic_wakes': 0,
    }


async def apply(service, bundle, runtime, save, create, publish):
    capabilities = await runtime(service, 'capabilities')
    if capabilities.get('execution_protocol', 0) < 2 or not {'inject', 'queue'} <= set(capabilities.get('input_modes', [])):
        raise ValueError('runtime does not support uniform inputs')
    if 1 not in capabilities.get('context_versions', []):
        raise ValueError('runtime cannot realize selected event contexts')
    checked = validate(bundle, service['config'], await runtime(service, 'backends'))
    bundle_digest = dbs.digest(bundle)

    with contextlib.closing(dbs.connect(service['root'])) as db:
        prior_import = dbs.get(db, 'imports', bundle['identity']['id'])
    if prior_import and prior_import.get('state') == 'active':
        if prior_import.get('digest') == bundle_digest:
            return prior_import
        raise ValueError('identity import is already active')

    save(service, 'stations', bundle['station'])
    for station in bundle.get('stations', []):
        save(service, 'stations', station)
    for value in bundle.get('streams', []):
        save(service, 'streams', value)
    with dbs.transaction(service['root']) as db:
        for value in bundle.get('sinks', []):
            old = dbs.get(db, 'sinks', value['id'])
            if old and {k: v for k, v in old.items() if k != 'enabled'} != {k: v for k, v in value.items() if k != 'enabled'}:
                if old.get('enabled'):
                    raise ValueError('sink binding changed during import')
            dbs.put(db, 'sinks', value['id'], {**value, 'enabled': bool(old.get('enabled', False)) if old else False})
    with dbs.transaction(service['root']) as db:
        old_identity = dbs.get(db, 'identities', bundle['identity']['id'])
        prior_import = dbs.get(db, 'imports', bundle['identity']['id'])
        if old_identity and old_identity['definition'] != bundle['identity'] and (
            prior_import is None or prior_import.get('state') == 'staged'
        ):
            fixed = lambda value: {key: item for key, item in value.items() if key not in ('context', 'event_history')}
            if fixed(old_identity['definition']) != fixed(bundle['identity']):
                raise ValueError('staged execution binding changed; create an explicit new binding')
            folder = context.identity_directory(service['root'], old_identity)
            config, _ = context.configuration(folder)
            if 'event_history' in bundle['identity']:
                config['event_history'] = bundle['identity']['event_history']
            else:
                config.pop('event_history', None)
            context.atomic(folder / 'agent.json', json.dumps(config, indent=2) + '\n')
            if old_identity['definition'].get('context', '') != bundle['identity'].get('context', ''):
                raise ValueError('startup knowledge changes require explicit reconciliation before reimport')
            old_identity.update(definition=bundle['identity'], bootstrap_context=bundle['identity'].get('context', ''))
            dbs.put(db, 'identities', old_identity['id'], old_identity)
    identity = await create(service, bundle['identity'])
    with dbs.transaction(service['root']) as db:
        imported = dbs.get(db, 'imports', bundle['identity']['id'])
        if imported and imported.get('state') == 'active':
            if imported.get('digest') == bundle_digest:
                return imported
            raise ValueError('identity import is already active')
        for item in bundle.get('history_events', []):
            publish(
                db,
                item['stream'],
                item['type'],
                item['payload'],
                item['publisher'],
                item['id'],
                item.get('causation'),
                item['at'],
                dispatch=False,
            )
        new_source_ids = {item['id'] for item in bundle.get('sources', [])}
        if imported and imported.get('state') == 'staged':
            for stale_id in set(imported.get('sources', [])) - new_source_ids:
                stale_source = dbs.get(db, 'sources', stale_id)
                if stale_source and not stale_source.get('enabled'):
                    db.execute("DELETE FROM objects WHERE kind='sources' AND id=?", (stale_id,))
                    db.execute("DELETE FROM objects WHERE kind='cursors' AND id=?", (stale_id,))
        for kind in ('sources', 'subscriptions'):
            for value in bundle.get(kind, []):
                previous = dbs.get(db, kind, value['id'])
                if previous and previous != value:
                    staged_update = (imported is None or imported.get('state') == 'staged') and (
                        (
                            kind == 'sources'
                            and not previous.get('enabled')
                            and (imported is None or value['id'] in imported.get('sources', []))
                        )
                        or (
                            kind == 'subscriptions'
                            and (
                                previous.get('target') == bundle['identity']['id']
                                or (imported is not None and previous.get('sink') in imported.get('sinks', []))
                            )
                        )
                    )
                    if not staged_update:
                        raise ValueError('bundle object has different settings: ' + value['id'])
                dbs.put(db, kind, value['id'], value)
        obligations.import_work(db, bundle)
        for ident, cursor in bundle.get('cursor_seeds', {}).items():
            source = dbs.require(db, 'sources', ident)
            if source.get('enabled'):
                raise ValueError('cannot reseed a live source cursor')
            dbs.put(db, 'cursors', ident, cursor)
        receipt = {
            **checked,
            'id': bundle['identity']['id'],
            'digest': bundle_digest,
            'sinks': [item['id'] for item in bundle.get('sinks', [])],
            'state': 'staged',
            'instance': identity['instance'],
            'provenance': bundle.get('provenance', {}),
        }
        dbs.put(db, 'imports', receipt['id'], receipt)
    return receipt


def activate(service, ident):
    with dbs.transaction(service['root']) as db:
        receipt = dbs.require(db, 'imports', ident)
        if receipt.get('state') == 'active':
            return receipt
        for source_id in receipt['sources']:
            source = dbs.require(db, 'sources', source_id)
            source['enabled'] = bool(source.get('activate_enabled', not source.get('paused', False)))
            dbs.put(db, 'sources', source_id, source)
        for sink_id in receipt.get('sinks', []):
            sink = dbs.require(db, 'sinks', sink_id)
            sink['enabled'] = bool(sink.get('activate_enabled', True))
            dbs.put(db, 'sinks', sink_id, sink)
        receipt['state'] = 'active'
        dbs.put(db, 'imports', ident, receipt)
        return receipt
