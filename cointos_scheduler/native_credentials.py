"""Resolve a worker's selected credential through stock OpenCode's source store.

The source native process owns refresh and its database lock. Workers retain
isolated sessions and receive only their admitted provider/account credential.
"""
import json
from pathlib import Path
from urllib.parse import urlparse, urlencode

from . import discovery, worker


class CredentialUnavailable(RuntimeError):
    pass


def resolve(config, instance, client_id):
    source = config.get('native_credentials')
    backend = config['backends'][instance['backend']]
    sync = instance.get('credential_sync') or {}
    if (not source or backend.get('mode') != 'opencode' or backend.get('provider') != 'openai'
            or sync.get('provider') != 'openai' or sync.get('source_db') != backend.get('source_db')):
        raise CredentialUnavailable('credential source is not configured for this execution')
    row = discovery._selected_row(discovery._credential_rows(sync['source_db'], 'openai', sync['id']), sync['id'])
    if not row:
        raise CredentialUnavailable('credential account is unavailable')
    current = json.loads(row['value'])
    if current.get('metadata', {}).get('clientID') != client_id:
        raise CredentialUnavailable('credential account has changed')
    record = json.loads(Path(source['service_file']).read_text())
    parsed = urlparse(record['url'])
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1'):
        raise CredentialUnavailable('credential source must be loopback')
    query = urlencode({'directory': source['directory']})
    # Keep the source server's administrator password inside the controller.
    result = worker.native(record['url'], record['password'], 'rpc/cointos.credentials/resolve?' + query,
                           {'input': {'id': sync['id'], 'clientID': client_id}}, timeout=40)
    value = result.get('output') or {}
    if (value.get('type') != 'oauth' or value.get('methodID') != 'chatgpt-token-sharing'
            or value.get('metadata', {}).get('clientID') != client_id
            or not isinstance(value.get('access'), str) or not isinstance(value.get('refresh'), str)):
        raise CredentialUnavailable('credential source returned an invalid account')
    return value
