"""Turn CointOS telemetry into resource facts and filter local backends against them."""
from dataclasses import dataclass, field

from .policy import backend_provider

LARGE_MODEL_THRESHOLD_BYTES = 4 * 1024**3
SMALL_MODEL_MAX_BYTES = 2 * 1024**3


@dataclass
class ResourceSnapshot:
    resident_models: list[dict] = field(default_factory=list)
    headroom_bytes: int | None = None
    server_used_bytes: int | None = None
    server_limit_bytes: int | None = None
    local_running: int = 0
    local_queued: int = 0
    local_active_instances: int = 0
    live_ewma_tps: float | None = None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def from_telemetry(snapshot):
    """Extract the router's resource view from a CointOS telemetry snapshot."""
    if not isinstance(snapshot, dict):
        return ResourceSnapshot()
    memory = _mapping(snapshot.get('memory'))
    generation = _mapping(snapshot.get('generation'))
    instances = snapshot.get('instances') or []
    if isinstance(instances, dict):
        instances = instances.values()
    active = sum(1 for item in instances if isinstance(item, dict) and item.get('active'))
    # Scheduler telemetry also lists configured local backends so the
    # dashboard can name them. Configuration alone does not establish
    # resident weights, so those entries are not resident-model facts.
    models = [
        model for model in (memory.get('models') or [])
        if isinstance(model, dict) and model.get('source') != 'configured'
    ]
    return ResourceSnapshot(
        resident_models=models,
        headroom_bytes=memory.get('headroom_bytes'),
        server_used_bytes=memory.get('server_used_bytes'),
        server_limit_bytes=memory.get('server_limit_bytes'),
        local_running=int(generation.get('running') or 0),
        local_queued=int(generation.get('queued') or 0),
        local_active_instances=active,
        live_ewma_tps=generation.get('live_ewma_tps'),
    )


def _model_bytes(model):
    sizes = [model.get(key) for key in ('weights_bytes', 'memory_bytes')]
    known = [size for size in sizes if size is not None]
    return max(known) if known else None


def _signature_tokens(name, info):
    values = [name, info.get('id'), info.get('model')]
    tokens = [str(value).lower() for value in values if value]
    tokens.extend(part for token in list(tokens) for part in token.split('/') if part)
    return tokens


def _resident_ids(models):
    return [str(model.get('id')).lower() for model in models if model.get('id')]


def _matches_resident(tokens, resident_ids):
    return any(
        token == resident or token in resident or resident in token
        for token in tokens
        for resident in resident_ids
    )


def filter_local_by_resources(backends, resources, *, default_local_backend=None):
    """Remove competing local backends while a large resident model owns the memory budget."""
    backends = {name: (info or {}) for name, info in backends.items()}
    permitted = dict(backends)
    excluded = {}
    local_names = [name for name, info in backends.items() if backend_provider(name, info) == 'local']
    if resources is None or not resources.resident_models or not local_names:
        return permitted, excluded

    models = [model for model in resources.resident_models if isinstance(model, dict)]
    if not models:
        return permitted, excluded

    sizes = [_model_bytes(model) for model in models]
    large_resident = any(size is None or size >= LARGE_MODEL_THRESHOLD_BYTES for size in sizes)
    if not large_resident:
        return permitted, excluded

    resident_ids = _resident_ids(models)
    default_resident = any('qfn' in item or 'default' in item for item in resident_ids)

    for name in local_names:
        info = backends[name]
        resident = _matches_resident(_signature_tokens(name, info), resident_ids)
        if not resident and default_local_backend == name and default_resident:
            resident = True
        if resident:
            continue

        size_class = info.get('size_class')
        estimated = info.get('estimated_bytes')
        small = size_class in ('small', 'tiny') or (
            estimated is not None and estimated <= SMALL_MODEL_MAX_BYTES
        )
        fits_headroom = resources.headroom_bytes is None or (
            estimated is not None and estimated <= resources.headroom_bytes
        )
        if small and fits_headroom:
            continue
        del permitted[name]
        excluded[name] = 'resident large local model occupies memory budget'

    if not any(name in permitted for name in local_names):
        fallback = default_local_backend if default_local_backend in local_names else local_names[0]
        permitted[fallback] = backends[fallback]
        excluded.pop(fallback, None)

    return permitted, excluded
