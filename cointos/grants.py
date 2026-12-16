"""Validate declared filesystem grants and inference locality."""
import os
from pathlib import Path


def _items(value, label):
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError(f'{label} must be a collection')
    return value


def _path(value, label):
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(f'{label} must be a path')
    text = os.fspath(value)
    if not isinstance(text, str) or not text.strip() or '\x00' in text:
        raise ValueError(f'{label} must be a nonempty path without null bytes')
    try:
        return Path(text).expanduser().resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f'cannot resolve {label}') from error


def _paths(value, label, single=False):
    values = [value] if single and isinstance(value, (str, os.PathLike)) else _items(value, label)
    return [_path(item, label) for item in values]


def _identities(value, label):
    values = _items(value, label)
    if any(not isinstance(item, str) or not item for item in values):
        raise ValueError(f'{label} must contain nonempty identity IDs')
    return set(values)


def _protected_rules(config):
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError('config must be a mapping')
    rules = config.get('protected_roots')
    parsed = []
    for rule in _items([] if rules is None else rules, 'protected_roots'):
        if not isinstance(rule, dict) or rule.get('path') is None:
            raise ValueError('protected_roots entry requires path')
        roots = _paths(rule['path'], 'protected_roots.path', single=True)
        if not roots:
            raise ValueError('protected_roots entry requires a path')
        if 'allowed_identity' in rule and 'allowed_identities' in rule:
            raise ValueError('specify allowed_identity or allowed_identities, not both')
        allowed = [rule['allowed_identity']] if 'allowed_identity' in rule else rule.get('allowed_identities', [])
        parsed.append((roots, _identities(allowed, 'allowed identities')))
    return parsed


def forbidden_roots(lineage, config):
    """Return resolved protected root paths that this authoritative lineage may not access."""
    lineage = _identities([] if lineage is None else lineage, 'lineage')
    denied = []
    for roots, allowed in _protected_rules(config):
        if lineage & allowed:
            continue
        denied.extend(str(root) for root in roots)
    return list(dict.fromkeys(denied))


def validate_station_config(station, lineage, config):
    """Only an allowed authoritative ancestor may receive overlapping grants.

    Resolve symlinks before comparing both ancestor directions. The controller
    supplies lineage; station names and prompt text confer no authority.
    """
    if not isinstance(station, dict) or station.get('directory') is None:
        raise ValueError('station directory is required')
    lineage = _identities([] if lineage is None else lineage, 'lineage')
    rules = _protected_rules(config)

    directory = _path(station['directory'], 'station directory')
    paths = [('filesystem_roots', path) for path in _paths(station['filesystem_roots'], 'filesystem_roots')] if 'filesystem_roots' in station else []
    for field in ('read_paths', 'knowledge_read', 'knowledge_write'):
        value = station.get(field)
        paths.extend((field, path) for path in _paths([] if value is None else value, field))
    if station.get('knowledge_project') is not None:
        paths.append(('knowledge_project', _path(station['knowledge_project'], 'knowledge_project')))

    for roots, allowed in rules:
        if lineage & allowed:
            continue
        if 'filesystem_roots' not in station and any(directory.is_relative_to(root) for root in roots):
            raise ValueError('identity lineage is not authorized for protected path grant (directory)')
        for field, path in paths:
            if any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
                raise ValueError(f'identity lineage is not authorized for protected path grant ({field})')
    return station


def validate_message(sender_local_only, target_location):
    if type(sender_local_only) is not bool:
        raise ValueError('sender_local_only must be boolean')
    if target_location not in ('local', 'hosted') or (sender_local_only and target_location != 'local'):
        raise ValueError('local-only sender cannot message a hosted or unknown target')
    return True
