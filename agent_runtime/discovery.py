"""Discover models configured in the user's OpenCode installation."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from urllib.parse import urlparse

DEFAULT_EXCLUDE_PROVIDERS = ('cointos', 'runtime', 'runtime-local')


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
    exclude = set(opts.get('exclude_providers', DEFAULT_EXCLUDE_PROVIDERS))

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
    return discovered


def merge_discovered(config):
    """Discover OpenCode models and merge into config['backends'] without clobbering explicit entries."""
    discovered = discover_opencode(config)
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


def sync_credential(source_db, target_db, provider):
    """Copy only the single matching credential row for provider into target_db."""
    if not source_db or not target_db or not provider:
        return False
    src_path = Path(source_db)
    dst_path = Path(target_db)
    if not src_path.is_file() or not dst_path.is_file():
        return False
    src = sqlite3.connect(f'file:{src_path}?mode=ro', uri=True)
    try:
        rows = src.execute(
            'SELECT id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated '
            'FROM credential WHERE integration_id = ?',
            (provider,),
        ).fetchall()
    except sqlite3.Error:
        return False
    finally:
        src.close()
    if not rows:
        return False
    dst = sqlite3.connect(str(dst_path))
    try:
        dst.executemany(
            'INSERT OR REPLACE INTO credential '
            '(id, integration_id, label, value, connector_id, method_id, active, time_created, time_updated) '
            'VALUES (?,?,?,?,?,?,?,?,?)',
            rows,
        )
        dst.commit()
    finally:
        dst.close()
    return True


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
