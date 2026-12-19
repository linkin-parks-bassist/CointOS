"""Discover models configured in the user's OpenCode installation."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cointos_router.policy import REMOVED_PROVIDERS
from cointos_router.resources import ResourceSnapshot, filter_local_by_resources

DEFAULT_EXCLUDE_PROVIDERS = ('cointos', 'runtime', 'runtime-local')
COPILOT_MODELS_URL = 'https://api.githubcopilot.com/models'


class _NoCredentialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_xdg():
    home = Path.home()
    return {
        'XDG_DATA_HOME': str(home / '.local/share/opencode2'),
        'XDG_CONFIG_HOME': str(home / '.config/opencode2'),
        'XDG_STATE_HOME': str(home / '.local/state/opencode2'),
        'XDG_CACHE_HOME': str(home / '.cache/opencode2'),
    }


def _is_loopback(url):
    try:
        host = (urlparse(str(url or '')).hostname or '').lower()
    except ValueError:
        return False
    return host in ('127.0.0.1', 'localhost', '::1')


def load_opencode_providers(config_home):
    path = Path(config_home) / 'opencode/opencode.json'
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    providers = data.get('providers') or data.get('provider') or {}
    return providers if isinstance(providers, dict) else {}


def _provider_location(provider_id, provider_cfg):
    if provider_id.lower() in ('lemonade', 'ollama', 'lmstudio', 'vllm', 'local'):
        return 'local'
    if isinstance(provider_cfg, dict):
        settings = provider_cfg.get('settings') or provider_cfg.get('options') or {}
        if _is_loopback(settings.get('baseURL') or settings.get('base_url')):
            return 'local'
    return 'hosted'


def copilot_integrator_models(source_db, provider_cfg=None, *, timeout=5.0):
    """Return model IDs enabled for integrator 'opencode', or None if unavailable."""
    row = _selected_row(_credential_rows(source_db, 'github-copilot')) if source_db else None
    if not row:
        return None
    try:
        credential = json.loads(row['value'])
    except (ValueError, TypeError):
        return None
    if not isinstance(credential, dict):
        return None
    token = credential.get('refresh') or credential.get('access')
    if not isinstance(token, str) or not token:
        return None
    url = COPILOT_MODELS_URL
    if isinstance(provider_cfg, dict):
        settings = provider_cfg.get('settings') or provider_cfg.get('options') or {}
        base = settings.get('baseURL') or settings.get('base_url') if isinstance(settings, dict) else None
        if isinstance(base, str) and base:
            if urlparse(base).scheme != 'https':
                return None
            url = base.rstrip('/') + '/models'
    request = Request(url, headers={
        'Authorization': f'Bearer {token}',
        'Copilot-Integration-Id': 'opencode',
        'Editor-Version': 'opencode',
        'Accept': 'application/json',
    })
    try:
        with build_opener(_NoCredentialRedirects()).open(request, timeout=timeout) as response:
            payload = json.load(response)
    except (OSError, ValueError, TypeError):
        return None
    items = payload.get('data') if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        return None
    allowed = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get('id')
        if not isinstance(model_id, str) or not model_id:
            continue
        policy = item.get('policy')
        if isinstance(policy, dict) and policy.get('state') not in (None, 'enabled'):
            continue
        allowed.add(model_id)
    return allowed or None


def discover_opencode(config):
    """Discover OpenCode models and return backend definitions keyed by provider/model."""
    spec = config.get('opencode_discovery')
    if not spec:
        return {}
    opts = spec if isinstance(spec, dict) else {}
    xdg = default_xdg()
    for key, opt_key in (
        ('XDG_DATA_HOME', 'xdg_data_home'),
        ('XDG_CONFIG_HOME', 'xdg_config_home'),
        ('XDG_STATE_HOME', 'xdg_state_home'),
        ('XDG_CACHE_HOME', 'xdg_cache_home'),
    ):
        if opts.get(opt_key):
            xdg[key] = str(Path(opts[opt_key]).expanduser())

    binary = str(Path(opts.get('binary') or config.get('opencode_binary') or (Path.home() / '.opencode/bin/opencode')).expanduser())
    if not Path(binary).is_file():
        return {}

    include = set(opts['include_providers']) if opts.get('include_providers') else None
    exclude = REMOVED_PROVIDERS.union(opts.get('exclude_providers', DEFAULT_EXCLUDE_PROVIDERS))

    env = {**os.environ, **xdg}
    try:
        result = subprocess.run(
            [binary, '--standalone', 'models'],
            capture_output=True,
            text=True,
            env=env,
            timeout=float(opts.get('timeout', 15)),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}

    custom_providers = load_opencode_providers(xdg['XDG_CONFIG_HOME'])
    source_db = str(Path(xdg['XDG_DATA_HOME']) / 'opencode/opencode.db')
    source_config = str(Path(xdg['XDG_CONFIG_HOME']) / 'opencode/opencode.json')

    discovered = {}
    for raw in result.stdout.splitlines():
        line = raw.strip()
        if not line or '/' not in line or ' ' in line:
            continue
        provider, model_id = line.split('/', 1)
        if not provider or not model_id:
            continue
        if provider in exclude:
            continue
        if include is not None and provider not in include:
            continue
        provider_cfg = custom_providers.get(provider)
        location = _provider_location(provider, provider_cfg)
        if location == 'local' and not opts.get('include_local', True):
            continue
        entry = {
            'mode': 'opencode',
            'location': location,
            'provider': provider,
            'model': model_id,
            'context': int(opts.get('default_context', 131072)),
            'output': int(opts.get('default_output', 32768)),
            'source': 'opencode',
            'source_db': source_db,
            'source_config': source_config,
            'discovered': True,
        }
        if isinstance(provider_cfg, dict):
            entry['provider_config'] = provider_cfg
        discovered[f'{provider}/{model_id}'] = entry
    if (
        opts.get('verify_copilot_models', True)
        and any(entry['provider'] == 'github-copilot' for entry in discovered.values())
    ):
        allowed_copilot = copilot_integrator_models(
            source_db,
            custom_providers.get('github-copilot'),
            timeout=min(float(opts.get('timeout', 15)), 5.0),
        )
        if allowed_copilot is not None:
            discovered = {
                name: entry
                for name, entry in discovered.items()
                if entry['provider'] != 'github-copilot' or entry['model'] in allowed_copilot
            }
    return discovered


def configured_resources(backends):
    """Configured local step engines are the resident-model view available at startup."""
    models = []
    for name, info in (backends or {}).items():
        if not isinstance(info, dict):
            continue
        if info.get('location') != 'local' or info.get('mode') != 'step':
            continue
        models.append({'id': info.get('model') or name, 'weights_bytes': info.get('weights_bytes')})
    return ResourceSnapshot(resident_models=models)


def _suppress_competing_local(config, discovered, resources):
    if resources is None or not discovered:
        return discovered
    explicit = config.get('backends') if isinstance(config.get('backends'), dict) else {}
    backends = {**explicit}
    for name, entry in discovered.items():
        backends.setdefault(name, entry)
    default_local = config.get('default_backend')
    if default_local not in backends or backends[default_local].get('location') != 'local':
        default_local = next(
            (name for name, info in explicit.items()
             if isinstance(info, dict) and info.get('location') == 'local'), None)
    permitted, _ = filter_local_by_resources(
        backends, resources, default_local_backend=default_local)
    return {name: entry for name, entry in discovered.items() if name in permitted}


def merge_discovered(config, resources=None):
    """Discover OpenCode models and merge into config['backends'] without clobbering explicit entries."""
    discovered = discover_opencode(config)
    if resources is not None:
        discovered = _suppress_competing_local(config, discovered, resources)
    backends = config.setdefault('backends', {})
    # Remove stale previously-discovered entries
    for name in [k for k, v in backends.items() if isinstance(v, dict) and v.get('discovered') and k not in discovered]:
        backends.pop(name, None)
    added = []
    for name, entry in discovered.items():
        if name in backends and not backends[name].get('discovered'):
            continue
        backends[name] = entry
        added.append(name)
    return {'discovered': len(added), 'backends': sorted(added)}


_CREDENTIAL_COLUMNS = (
    'id', 'integration_id', 'label', 'value', 'connector_id',
    'method_id', 'active', 'time_created', 'time_updated',
)


def _credential_rows_from(connection, provider, credential_id=None):
    sql = (
        'SELECT id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated '
        'FROM credential WHERE integration_id = ?'
    )
    arguments = [provider]
    if credential_id:
        sql += ' AND id = ?'
        arguments.append(credential_id)
    return [dict(zip(_CREDENTIAL_COLUMNS, row)) for row in connection.execute(sql, arguments)]


def _credential_rows(db_path, provider, credential_id=None):
    """Read credential rows for internal comparison only; callers never log them."""
    path = Path(db_path)
    if not path.is_file():
        return []
    connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        return _credential_rows_from(connection, provider, credential_id)
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def _selected_row(rows, credential_id=None):
    """Choose the canonical row: exact ID, then active, then newest revision."""
    if not rows:
        return None
    if credential_id:
        return next((row for row in rows if row['id'] == credential_id), None)
    active = [row for row in rows if row.get('active')]
    return max(active or rows, key=lambda row: int(row.get('time_updated') or 0))


def credential_digest(row):
    """Stable digest for CAS comparison; never includes the secret in results."""
    if not row:
        return None
    material = '\x00'.join(str(row.get(name) or '') for name in _CREDENTIAL_COLUMNS)
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


def credential_baseline(source_db, provider, credential_id=None):
    """Capture the canonical row identity and revision without copying it."""
    row = _selected_row(_credential_rows(source_db, provider, credential_id), credential_id)
    if not row:
        return None
    return {
        'source_db': str(source_db),
        'provider': provider,
        'id': row['id'],
        'time_updated': int(row['time_updated']),
        'digest': credential_digest(row),
    }


class CredentialAccountMismatch(RuntimeError):
    """The worker holds a different account for the provider than canonical."""


def sync_credential(source_db, target_db, provider, credential_id=None):
    """Copy the selected provider credential forward only when target is older.

    The target is re-read and updated in one ``BEGIN IMMEDIATE`` transaction,
    so a native refresh racing this copy cannot be overwritten. A target row
    with the same credential ID but a newer revision is left alone. A target
    row for a different account fails closed instead of silently running the
    worker on the wrong account.
    """
    if not source_db or not target_db or not provider:
        return False
    src_path = Path(source_db)
    dst_path = Path(target_db)
    if not src_path.is_file() or not dst_path.is_file():
        return False
    selected = _selected_row(_credential_rows(src_path, provider, credential_id), credential_id)
    if not selected:
        return False
    destination = sqlite3.connect(dst_path.absolute().as_uri() + '?mode=rw', uri=True, timeout=5)
    try:
        destination.execute('BEGIN IMMEDIATE')
        target_rows = _credential_rows_from(destination, provider)
        target = next((row for row in target_rows if row['id'] == selected['id']), None)
        if target_rows and target is None:
            others = ','.join(sorted(str(row['id']) for row in target_rows))
            destination.rollback()
            raise CredentialAccountMismatch(
                f'credential account mismatch for {provider}: '
                f'canonical {selected["id"]} is not the worker account {others}'
            )
        if target and int(target['time_updated']) >= int(selected['time_updated']):
            destination.rollback()
            return False
        if target:
            cursor = destination.execute(
                'UPDATE credential SET label=?, value=?, connector_id=?, method_id=?, active=?, '
                'time_created=?, time_updated=? WHERE id=? AND integration_id=? AND time_updated=?',
                (
                    selected['label'], selected['value'], selected['connector_id'],
                    selected['method_id'], selected['active'], selected['time_created'],
                    selected['time_updated'], selected['id'], provider, target['time_updated'],
                ),
            )
            if cursor.rowcount != 1:
                destination.rollback()
                return False
        else:
            destination.execute(
                'INSERT INTO credential '
                '(id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated) '
                'VALUES (?,?,?,?,?,?,?,?,?)',
                tuple(selected[name] for name in _CREDENTIAL_COLUMNS),
            )
        destination.commit()
        return True
    except sqlite3.Error:
        with contextlib.suppress(sqlite3.Error):
            destination.rollback()
        return False
    finally:
        destination.close()


def reconcile_credential(source_db, worker_db, provider, baseline, credential_id=None):
    """Adopt a worker-refreshed credential only if canonical is still the baseline.

    This is a compare-and-swap back into the canonical database after a worker
    has stopped. It repairs the stale-write direction of the old copy-only
    sync, and adopts a stopped worker's strictly newer refresh even when
    canonical advanced meanwhile, so a valid rotated token is not stranded.
    It does not serialize refreshes while more than one worker is live;
    that remains the broker's job.
    """
    if not source_db or not worker_db or not provider or not baseline:
        return {'adopted': False, 'reason': 'missing-input'}
    credential_id = credential_id or baseline.get('id')
    source_path = Path(source_db)
    worker_path = Path(worker_db)
    if not source_path.is_file() or not worker_path.is_file():
        return {'adopted': False, 'reason': 'missing-database'}
    worker_row = _selected_row(_credential_rows(worker_path, provider, credential_id), credential_id)
    if not worker_row:
        return {'adopted': False, 'reason': 'worker-missing'}
    if provider == 'openai':
        from .openai_lease import PLACEHOLDER
        try:
            projected = json.loads(worker_row['value'])
        except ValueError:
            projected = None
        if isinstance(projected, dict) and projected.get('refresh') == PLACEHOLDER:
            return {'adopted': False, 'reason': 'access-only'}
    if int(worker_row['time_updated']) <= int(baseline.get('time_updated') or 0):
        return {'adopted': False, 'reason': 'worker-not-newer'}

    connection = sqlite3.connect(source_path.absolute().as_uri() + '?mode=rw', uri=True, timeout=5)
    try:
        connection.execute('BEGIN IMMEDIATE')
        current = _selected_row(
            _credential_rows_from(connection, provider, credential_id), credential_id
        )
        if not current:
            connection.rollback()
            return {'adopted': False, 'reason': 'canonical-missing'}
        if credential_digest(current) != baseline.get('digest'):
            # Canonical advanced after this worker captured its baseline. A
            # worker row strictly newer than canonical's current revision is a
            # later refresh on the same lineage and is the token the provider
            # now honours; an older or equal row may descend from a superseded
            # copy and must not win. Refreshing an already-superseded refresh
            # secret fails, so a written row is a successful later redemption.
            if int(worker_row['time_updated']) <= int(current['time_updated']):
                connection.rollback()
                return {'adopted': False, 'reason': 'canonical-advanced'}
        connection.execute(
            'UPDATE credential SET label=?, value=?, connector_id=?, method_id=?, active=?, '
            'time_created=?, time_updated=? WHERE id=? AND integration_id=?',
            (
                worker_row['label'], worker_row['value'], worker_row['connector_id'],
                worker_row['method_id'], worker_row['active'], worker_row['time_created'],
                worker_row['time_updated'], credential_id, provider,
            ),
        )
        connection.commit()
        return {'adopted': True, 'reason': 'worker-refreshed'}
    except sqlite3.Error:
        with contextlib.suppress(sqlite3.Error):
            connection.rollback()
        return {'adopted': False, 'reason': 'database-error'}
    finally:
        connection.close()


def discover_disk_models(directories=None):
    """Scan local model directories for GGUF / safetensors model files and return metadata."""
    roots = directories or [Path.home() / '.cache/halogen-models', Path.home() / '.cache/llama.cpp']
    found = []
    for raw in roots:
        base = Path(raw).expanduser()
        if not base.is_dir():
            continue
        for path in sorted(base.rglob('*')):
            if not path.is_file():
                continue
            if path.suffix.lower() == '.gguf' or path.name == 'config.json':
                stat = path.stat()
                found.append({
                    'name': path.stem if path.suffix.lower() == '.gguf' else path.parent.name,
                    'path': str(path),
                    'format': 'gguf' if path.suffix.lower() == '.gguf' else 'hf-dir',
                    'size_bytes': stat.st_size,
                    'mtime': stat.st_mtime,
                })
    return found
