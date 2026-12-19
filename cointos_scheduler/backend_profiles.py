"""Optional, exact-match tuning for local native routes, separate from engine selection."""
import json
import math

from . import model

FLAGS = {'resident_guards', 'resident_injection', 'save_terminal_ephemera', 'defer_idle_saves'}
TOKENS = {'prefill_progress_tokens', 'chunk_tokens', 'read_chunk_tokens', 'initial_prefill_chunk_tokens'}
MATCH = {'model', 'adapter', 'namespace'}


def load(path):
    config = json.loads(path.read_text())
    profiles = path.with_suffix('.profiles.json')
    if profiles.exists():
        config['backend_profiles'] = json.loads(profiles.read_text())
    return config


def resolve(config):
    """Apply profiles to normalized routes and return a safe preview."""
    profiles = config.get('backend_profiles', {})
    if not isinstance(profiles, dict):
        raise ValueError('backend_profiles must map names to profiles')
    matches = {}
    for name, profile in profiles.items():
        if not name or not isinstance(profile, dict) or set(profile) != {'match', 'settings'}:
            raise ValueError(f'invalid backend profile {name!r}')
        match, settings = profile['match'], profile['settings']
        if not isinstance(match, dict) or set(match) != MATCH or not all(
                isinstance(v, str) and v for v in match.values()):
            raise ValueError(f'{name}: match requires model, adapter and namespace')
        key = tuple(sorted(match.items()))
        if key in matches:
            raise ValueError(f'{name} duplicates {matches[key]}')
        matches[key] = name
        if not isinstance(settings, dict):
            raise ValueError(f'{name}: settings must be an object')
        for field, value in settings.items():
            if field in ('slice_seconds', 'idle_snapshot_interval_seconds') and type(value) in (int, float) and math.isfinite(value) and value > 0:
                continue
            if field in FLAGS and type(value) is bool:
                continue
            if field in TOKENS and type(value) is int and value > 0:
                continue
            raise ValueError(f'{name}: unknown or invalid setting {field}')
    preview = {}
    for route, backend in config['backends'].items():
        if backend.get('location') != 'local' or backend.get('mode') != 'step':
            continue
        key = tuple(sorted((k, backend.get(k)) for k in MATCH))
        name = matches.get(key)
        if name:
            backend.update({k: v for k, v in profiles[name]['settings'].items() if k != 'slice_seconds'})
        preview[route] = {'profile': name, 'settings': {
            k: backend[k] for k in FLAGS | TOKENS | {'idle_snapshot_interval_seconds'} if k in backend}}
    # These controls are shared by the dashboard. Only supply a common
    # default when every active local step route agrees.
    for field in ('slice_seconds', 'chunk_tokens', 'read_chunk_tokens', 'initial_prefill_chunk_tokens'):
        values = {profiles[r['profile']]['settings'].get(field) if r['profile'] else None
                  for r in preview.values()}
        if len(values) == 1 and None not in values:
            config[field] = values.pop()
    return preview


def preview(path):
    config = load(path)
    for backend in config['backends'].values():
        model.validate(backend)
    routes = resolve(config)
    return {'routes': routes, 'slice_seconds': config.get('slice_seconds', 1)}


def settings_key(config):
    # Dashboard controls adjust the entire active set of local step routes.
    if not config.get('backend_profiles'):
        return 'scheduler'
    keys = {tuple(b.get(k, '') for k in sorted(MATCH)) for b in config['backends'].values()
            if b.get('location') == 'local' and b.get('mode') == 'step'}
    return 'scheduler:' + json.dumps(sorted(keys), separators=(',', ':'))
