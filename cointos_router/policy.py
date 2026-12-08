"""Privacy and compaction policy over plain backend data."""
import os

REMOVED_PROVIDERS = frozenset({'deepseek', 'inco'})


class ProviderDirectoryRestriction(ValueError):
    """A provider may never run in this directory, so retrying cannot succeed.

    Retry loops that treat ordinary ``ValueError`` as transient must test for
    this subclass explicitly: a delivery to a job whose backend is pinned to a
    provider forbidden at its station is terminal, not pending work.
    """

# Longest/most specific prefixes are evaluated independently; a directory that
# falls under several rules is restricted to the intersection of their providers.
DEFAULT_DIRECTORY_RULES = {
    os.path.expanduser('~/Work'): ['local', 'github-copilot'],
    os.path.expanduser('~/Personal'): ['local'],
}


def backend_provider(name, info):
    """Return the provider that owns a backend, treating local locations as ``local``."""
    if info.get('location') == 'local':
        return 'local'
    return info.get('provider') or name.split('/', 1)[0]


COPILOT_ALLOWED_DIRS = (
    os.path.expanduser('~/Work'),
    os.path.expanduser('~/Projects/CointOS'),
)


def provider_directory_error(provider, directory):
    """Copilot is reserved for ~/Work and ~/Projects/CointOS, including explicit choices and fallback."""
    if provider in REMOVED_PROVIDERS:
        return 'provider is disabled in CointOS'
    if provider == 'github-copilot':
        path = os.path.realpath(os.path.expanduser(directory)) if directory else ''
        allowed = tuple(os.path.realpath(d) for d in COPILOT_ALLOWED_DIRS)
        if not any(path == root or path.startswith(root + os.sep) for root in allowed):
            return 'GitHub Copilot is restricted to ~/Work and ~/Projects/CointOS'
    return None


def directory_allowed_providers(directory, directory_rules=None):
    """Return providers permitted below ``directory``, or ``None`` when no rule matches."""
    if directory is None:
        return None
    rules = DEFAULT_DIRECTORY_RULES if directory_rules is None else directory_rules
    path = os.path.normpath(os.path.expanduser(directory))
    allowed = None
    for prefix, providers in rules.items():
        normalized = os.path.normpath(os.path.expanduser(prefix))
        if path == normalized or path.startswith(normalized + os.sep):
            current = set(providers)
            allowed = current if allowed is None else allowed & current
    return allowed


def effective_providers(station=None, allowed_providers=None, directory_rules=None):
    """Intersect every active provider restriction; ``None`` means unrestricted."""
    station = station or {}
    limits = []
    if allowed_providers is not None:
        limits.append(set(allowed_providers))
    if station.get('allowed_providers') is not None:
        limits.append(set(station['allowed_providers']))
    elif station.get('local_only'):
        limits.append({'local'})
    directory_limit = directory_allowed_providers(station.get('directory'), directory_rules)
    if directory_limit is not None:
        limits.append(directory_limit)
    if not limits:
        return None
    result = limits[0]
    for limit in limits[1:]:
        result &= limit
    return result


def filter_permitted_backends(backends, *, allowed_providers, compaction=True, directory=None):
    """Split backends into those permitted by policy and per-backend exclusion reasons."""
    permitted = {}
    excluded = {}
    for name, info in backends.items():
        info = info or {}
        provider = backend_provider(name, info)
        directory_error = provider_directory_error(provider, directory)
        if directory_error:
            excluded[name] = directory_error
            continue
        if info.get('available') is False:
            excluded[name] = 'recent inference failure; backend is unavailable'
            continue
        if allowed_providers is not None and provider not in allowed_providers:
            excluded[name] = f'provider {provider!r} is not permitted here'
            continue
        if not compaction and provider != 'local':
            excluded[name] = 'compaction is disabled, so hosted backends are excluded'
            continue
        permitted[name] = info
    return permitted, excluded
