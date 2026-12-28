"""Named host and runtime system metrics plus composable condition evaluation.

Every metric is read lazily on demand using bounded kernel/runtime reads so
unused metrics cost zero CPU and zero I/O.  Conditions compose named metrics
and file predicates via ``all`` / ``any`` / ``not`` combinators for model-free
gating on timers, metric-watch sources, and event subscriptions.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import threading
import time

from . import telemetry

_CACHE_LOCK = threading.Lock()
_GROUP_CACHE: dict[str, tuple[float, dict[str, float | None]]] = {}
_GROUP_TTL_SECONDS: dict[str, float] = {
    'host': 2.0,
    'cpu': 2.0,
    'disk': 5.0,
    'network': 2.0,
    'scheduler': 3.0,
}


def clear_cache() -> None:
    """Clear the shared TTL metric sample cache (primarily for tests)."""
    with _CACHE_LOCK:
        _GROUP_CACHE.clear()

OPS = {
    '==': lambda a, b: a == b,
    '!=': lambda a, b: a != b,
    '<': lambda a, b: a < b,
    '<=': lambda a, b: a <= b,
    '>': lambda a, b: a > b,
    '>=': lambda a, b: a >= b,
}

MAX_DEPTH = 8
MAX_CLAUSES = 32

CATALOG: dict[str, dict[str, str]] = {
    # GPU
    'gpu.busy_percent': {'group': 'gpu', 'unit': '%', 'description': 'GPU utilization percentage (0-100).'},
    'gpu.temp_c': {'group': 'gpu', 'unit': 'C', 'description': 'GPU temperature in degrees Celsius.'},
    'gpu.power_w': {'group': 'gpu', 'unit': 'W', 'description': 'GPU power draw in watts.'},
    'gpu.clock_mhz': {'group': 'gpu', 'unit': 'MHz', 'description': 'GPU shader clock frequency in MHz.'},
    'gpu.vram_used_bytes': {'group': 'gpu', 'unit': 'bytes', 'description': 'Dedicated VRAM used in bytes.'},
    'gpu.vram_total_bytes': {'group': 'gpu', 'unit': 'bytes', 'description': 'Dedicated VRAM total in bytes.'},
    'gpu.vram_used_percent': {'group': 'gpu', 'unit': '%', 'description': 'Dedicated VRAM utilization percentage.'},
    # Memory
    'memory.available_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'OS MemAvailable in bytes.'},
    'memory.used_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'OS MemTotal minus MemAvailable in bytes.'},
    'memory.resident_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'OS MemTotal minus MemFree in bytes.'},
    'memory.total_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'OS MemTotal in bytes.'},
    'memory.used_percent': {'group': 'memory', 'unit': '%', 'description': 'Host memory used percentage.'},
    'memory.swap_used_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'Swap used in bytes.'},
    'memory.swap_total_bytes': {'group': 'memory', 'unit': 'bytes', 'description': 'Swap total in bytes.'},
    'memory.swap_used_percent': {'group': 'memory', 'unit': '%', 'description': 'Swap utilization percentage.'},
    # CPU
    'cpu.load_1m': {'group': 'cpu', 'unit': 'load', 'description': '1-minute host load average.'},
    'cpu.load_5m': {'group': 'cpu', 'unit': 'load', 'description': '5-minute host load average.'},
    'cpu.load_15m': {'group': 'cpu', 'unit': 'load', 'description': '15-minute host load average.'},
    'cpu.count': {'group': 'cpu', 'unit': 'cores', 'description': 'Logical CPU count.'},
    'cpu.load_per_core': {'group': 'cpu', 'unit': 'ratio', 'description': '1-minute load average divided by logical CPU count.'},
    # Disk
    'disk.root.free_bytes': {'group': 'disk', 'unit': 'bytes', 'description': 'Free space on / in bytes.'},
    'disk.root.used_percent': {'group': 'disk', 'unit': '%', 'description': 'Disk used percentage on /.'},
    'disk.home.free_bytes': {'group': 'disk', 'unit': 'bytes', 'description': 'Free space on $HOME filesystem in bytes.'},
    'disk.home.used_percent': {'group': 'disk', 'unit': '%', 'description': 'Disk used percentage on $HOME filesystem.'},
    # Network
    'network.rx_bytes': {'group': 'network', 'unit': 'bytes', 'description': 'Cumulative received bytes across non-loopback interfaces.'},
    'network.tx_bytes': {'group': 'network', 'unit': 'bytes', 'description': 'Cumulative transmitted bytes across non-loopback interfaces.'},
    # Scheduler (live runtime telemetry)
    'scheduler.running': {'group': 'scheduler', 'unit': 'count', 'description': 'Currently executing local/managed inference requests.'},
    'scheduler.queued': {'group': 'scheduler', 'unit': 'count', 'description': 'Queued inference requests waiting for a slot.'},
    'scheduler.decode_tps': {'group': 'scheduler', 'unit': 'tok/s', 'description': 'Live aggregate decode throughput in tokens/sec.'},
    'scheduler.prefill_tps': {'group': 'scheduler', 'unit': 'tok/s', 'description': 'Live aggregate prefill throughput in tokens/sec.'},
    'scheduler.headroom_bytes': {'group': 'scheduler', 'unit': 'bytes', 'description': 'Scheduler admission memory headroom in bytes.'},
    'scheduler.local_active': {'group': 'scheduler', 'unit': 'count', 'description': 'Active local-agent seats.'},
    'scheduler.local_benched': {'group': 'scheduler', 'unit': 'count', 'description': 'Benched local agents waiting for a seat.'},
    # Local clock
    'time.hour': {'group': 'time', 'unit': 'hour', 'description': 'Local wall-clock hour (0-23).'},
    'time.minute': {'group': 'time', 'unit': 'minute', 'description': 'Local wall-clock minute (0-59).'},
    'time.weekday': {'group': 'time', 'unit': 'day', 'description': 'Local day of week (0=Mon..6=Sun).'},
    'time.is_night': {'group': 'time', 'unit': 'flag', 'description': '1 during overnight window (23:00-07:00 local), else 0.'},
}


def _pct(used, total):
    if used is None or total is None or total <= 0:
        return None
    return round((float(used) / float(total)) * 100.0, 2)


def _read_cpu() -> dict[str, float | None]:
    cores = float(os.cpu_count() or 1)
    try:
        parts = Path('/proc/loadavg').read_text().split()
        l1, l5, l15 = float(parts[0]), float(parts[1]), float(parts[2])
    except (OSError, ValueError, IndexError):
        return {'cpu.load_1m': None, 'cpu.load_5m': None, 'cpu.load_15m': None,
                'cpu.count': cores, 'cpu.load_per_core': None}
    return {
        'cpu.load_1m': l1,
        'cpu.load_5m': l5,
        'cpu.load_15m': l15,
        'cpu.count': cores,
        'cpu.load_per_core': round(l1 / cores, 4),
    }


def _statvfs_pair(path: str | Path, prefix: str) -> dict[str, float | None]:
    try:
        st = os.statvfs(str(path))
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = max(0, total - st.f_bfree * st.f_frsize)
        return {
            f'{prefix}.free_bytes': float(free),
            f'{prefix}.used_percent': _pct(used, total),
        }
    except OSError:
        return {f'{prefix}.free_bytes': None, f'{prefix}.used_percent': None}


def _read_disk() -> dict[str, float | None]:
    return {
        **_statvfs_pair('/', 'disk.root'),
        **_statvfs_pair(Path.home(), 'disk.home'),
    }


def _read_network() -> dict[str, float | None]:
    rx = tx = 0.0
    try:
        for line in Path('/proc/net/dev').read_text().splitlines()[2:]:
            if ':' not in line:
                continue
            iface, rest = line.split(':', 1)
            if iface.strip() == 'lo':
                continue
            cols = rest.split()
            if len(cols) >= 9:
                rx += float(cols[0])
                tx += float(cols[8])
        return {'network.rx_bytes': rx, 'network.tx_bytes': tx}
    except (OSError, ValueError):
        return {'network.rx_bytes': None, 'network.tx_bytes': None}


def _read_time(now: float | None = None) -> dict[str, float]:
    local = time.localtime(time.time() if now is None else now)
    return {
        'time.hour': float(local.tm_hour),
        'time.minute': float(local.tm_min),
        'time.weekday': float(local.tm_wday),
        'time.is_night': 1.0 if (local.tm_hour >= 23 or local.tm_hour < 7) else 0.0,
    }


def _read_host_metrics() -> dict[str, float | None]:
    h = telemetry.host()
    vram_u, vram_t = h.get('vram_used_bytes'), h.get('vram_total_bytes')
    ram_u, ram_t = h.get('ram_used_bytes'), h.get('ram_total_bytes')
    sw_u, sw_t = h.get('swap_used_bytes'), h.get('swap_total_bytes')
    return {
        'gpu.busy_percent': h.get('gpu_busy_percent'),
        'gpu.temp_c': h.get('gpu_temp_c'),
        'gpu.power_w': h.get('gpu_power_w'),
        'gpu.clock_mhz': h.get('gpu_clock_mhz'),
        'gpu.vram_used_bytes': vram_u,
        'gpu.vram_total_bytes': vram_t,
        'gpu.vram_used_percent': _pct(vram_u, vram_t),
        'memory.available_bytes': h.get('ram_available_bytes'),
        'memory.used_bytes': ram_u,
        'memory.resident_bytes': h.get('ram_resident_bytes'),
        'memory.total_bytes': ram_t,
        'memory.used_percent': _pct(ram_u, ram_t),
        'memory.swap_used_bytes': sw_u,
        'memory.swap_total_bytes': sw_t,
        'memory.swap_used_percent': _pct(sw_u, sw_t),
    }


def _read_scheduler_metrics(service=None) -> dict[str, float | None]:
    empty = {k: None for k, meta in CATALOG.items() if meta['group'] == 'scheduler'}
    if not isinstance(service, dict) or not (service.get('config') or {}).get('scheduler_url'):
        return empty
    try:
        raw = telemetry.runtime_call(service, 'telemetry')
    except Exception:
        return empty
    if not isinstance(raw, dict):
        return empty
    gen = raw.get('generation') if isinstance(raw.get('generation'), dict) else {}
    tp = raw.get('throughput') if isinstance(raw.get('throughput'), dict) else {}
    mem = raw.get('memory') if isinstance(raw.get('memory'), dict) else {}
    la = ((raw.get('admission') or {}).get('local_agents')
          if isinstance(raw.get('admission'), dict) else {}) or {}
    return {
        'scheduler.running': telemetry.number(gen.get('running')),
        'scheduler.queued': telemetry.number(gen.get('queued')),
        'scheduler.decode_tps': telemetry.number(tp.get('decode_tps', tp.get('total_tps'))),
        'scheduler.prefill_tps': telemetry.number(tp.get('prefill_tps', tp.get('prefill_total_tps'))),
        'scheduler.headroom_bytes': telemetry.number(mem.get('headroom_bytes'), signed=True),
        'scheduler.local_active': telemetry.number(la.get('active')),
        'scheduler.local_benched': telemetry.number(la.get('benched')),
    }


class _SampleCache:
    """Per-evaluation lazy reader so compound conditions never double-read a group."""
    def __init__(self, *, service=None, now: float | None = None, overrides: dict[str, float | None] | None = None):
        self.service = service
        self.now = now
        self.overrides = overrides
        self._groups: dict[str, dict[str, float | None]] = {}

    def get(self, name: str) -> float | None:
        if self.overrides is not None and name in self.overrides:
            return self.overrides[name]
        meta = CATALOG.get(name)
        if meta is None:
            return None
        group = meta['group']
        bucket_key = 'host' if group in ('gpu', 'memory') else group
        if bucket_key not in self._groups:
            ttl = _GROUP_TTL_SECONDS.get(bucket_key, 0.0)
            cached = None
            if ttl > 0.0:
                mono = time.monotonic()
                with _CACHE_LOCK:
                    entry = _GROUP_CACHE.get(bucket_key)
                    if entry is not None and (mono - entry[0]) < ttl:
                        cached = entry[1]
            if cached is not None:
                self._groups[bucket_key] = cached
            else:
                if bucket_key == 'host':
                    sampled = _read_host_metrics()
                elif bucket_key == 'cpu':
                    sampled = _read_cpu()
                elif bucket_key == 'disk':
                    sampled = _read_disk()
                elif bucket_key == 'network':
                    sampled = _read_network()
                elif bucket_key == 'time':
                    sampled = _read_time(self.now)
                elif bucket_key == 'scheduler':
                    sampled = _read_scheduler_metrics(self.service)
                else:
                    sampled = {}
                self._groups[bucket_key] = sampled
                if ttl > 0.0:
                    with _CACHE_LOCK:
                        _GROUP_CACHE[bucket_key] = (time.monotonic(), sampled)
        val = self._groups[bucket_key].get(name)
        if val is None or isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            return None
        return float(val)


def catalog(*, include_values: bool = False, group: str | None = None, service=None) -> list[dict]:
    """Return the discoverable catalog of named system metrics, optionally with live values."""
    cache = _SampleCache(service=service) if include_values else None
    items = []
    for name in sorted(CATALOG):
        meta = CATALOG[name]
        if group and meta['group'] != group:
            continue
        entry = {'name': name, 'group': meta['group'], 'unit': meta['unit'], 'description': meta['description']}
        if cache is not None:
            entry['value'] = cache.get(name)
        items.append(entry)
    return items


def _validate_file_path(raw_path, *, read_roots=None, forbidden_roots=None) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError('when.path must be a nonempty path string')
    resolved = Path(raw_path).expanduser().resolve()
    forbidden = [Path(item).expanduser().resolve() for item in (forbidden_roots or ())]
    if any(resolved.is_relative_to(denied) for denied in forbidden):
        raise ValueError('when.path overlaps protected root')
    if read_roots is not None:
        allowed = [Path(item).expanduser().resolve() for item in read_roots]
        if not resolved.is_relative_to(Path('/sys')) and not any(resolved.is_relative_to(root) for root in allowed):
            raise ValueError('when.path is outside station read grants')
    return str(resolved)


_LEAF_RE = re.compile(r'^\s*(\S+)\s*(==|!=|<=|>=|<|>)\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$')


def _parse_when_expr(expr: str) -> dict:
    """Parse ergonomic shorthand like ``'gpu.busy_percent <= 5 and time.is_night == 1'`` into canonical AST."""
    text = expr.strip()
    if not text:
        raise ValueError('when expression cannot be empty')
    or_parts = re.split(r'\s+or\s+', text, flags=re.IGNORECASE)
    if len(or_parts) > 1:
        return {'any': [_parse_when_expr(part) for part in or_parts]}
    and_parts = re.split(r'\s+and\s+', text, flags=re.IGNORECASE)
    if len(and_parts) > 1:
        return {'all': [_parse_when_expr(part) for part in and_parts]}
    if re.match(r'^not\s+', text, flags=re.IGNORECASE):
        return {'not': _parse_when_expr(text[4:])}
    m = _LEAF_RE.match(text)
    if not m:
        raise ValueError(f'invalid when expression: {expr!r}; expected "<metric|path|field> <op> <number>"')
    lhs, op, raw_num = m.group(1), m.group(2), m.group(3)
    num = float(raw_num)
    if lhs in CATALOG:
        return {'metric': lhs, 'op': op, 'value': num}
    if lhs.startswith('/') or lhs.startswith('~/'):
        return {'path': lhs, 'op': op, 'value': num}
    if lhs.startswith('payload.') or lhs in ('seq', 'at'):
        return {'field': lhs, 'op': op, 'value': num}
    raise ValueError(f'unknown metric/path/field in when expression: {lhs!r}; call list_metrics for available names')


def validate_when(when, *, read_roots=None, forbidden_roots=None, _depth: int = 0) -> dict:
    """Validate a single or composable (`all`/`any`/`not`) declarative condition, accepting string shorthand."""
    if _depth > MAX_DEPTH:
        raise ValueError(f'when condition nesting exceeds maximum depth ({MAX_DEPTH})')
    if isinstance(when, str):
        when = _parse_when_expr(when)
    if not isinstance(when, dict) or not when:
        raise ValueError('when must be a non-empty object or expression string')
    keys = set(when)
    if keys == {'all'} or keys == {'any'}:
        comb = next(iter(keys))
        clauses = when[comb]
        if not isinstance(clauses, list) or not clauses or len(clauses) > MAX_CLAUSES:
            raise ValueError(f'when.{comb} must be a non-empty list of up to {MAX_CLAUSES} conditions')
        return {comb: [validate_when(c, read_roots=read_roots, forbidden_roots=forbidden_roots, _depth=_depth + 1) for c in clauses]}
    if keys == {'not'}:
        return {'not': validate_when(when['not'], read_roots=read_roots, forbidden_roots=forbidden_roots, _depth=_depth + 1)}
    has_metric = 'metric' in when
    has_path = 'path' in when
    has_field = 'field' in when
    if sum((has_metric, has_path, has_field)) != 1:
        raise ValueError('when leaf requires exactly one of metric, path or field (or combinator all/any/not)')
    leaf_key = 'metric' if has_metric else ('path' if has_path else 'field')
    allowed_keys = {leaf_key, 'op', 'value'}
    unknown = keys - allowed_keys
    if unknown:
        raise ValueError('unknown when fields: ' + ', '.join(sorted(unknown)))
    op = when.get('op')
    if op not in OPS:
        raise ValueError('when.op must be one of: ==, !=, <, <=, >, >=')
    threshold = when.get('value')
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold):
        raise ValueError('when.value must be a finite number')
    if has_metric:
        metric = when.get('metric')
        if not isinstance(metric, str) or metric not in CATALOG:
            raise ValueError(f'unknown system metric: {metric!r}; call list_metrics for available names')
        return {'metric': metric, 'op': op, 'value': float(threshold)}
    if has_field:
        fld = when.get('field')
        if not isinstance(fld, str) or not fld.strip():
            raise ValueError('when.field must be a nonempty dotted field path')
        return {'field': fld.strip(), 'op': op, 'value': float(threshold)}
    resolved = _validate_file_path(when.get('path'), read_roots=read_roots, forbidden_roots=forbidden_roots)
    return {'path': resolved, 'op': op, 'value': float(threshold)}


def _read_file_number(path: str) -> float | None:
    try:
        with Path(path).open('rb') as handle:
            raw = handle.read(256).decode('utf-8', errors='replace').strip()
        if not raw:
            return None
        val = float(raw.split()[0])
        return val if math.isfinite(val) else None
    except (OSError, ValueError):
        return None


def _read_event_field(event, dotted: str) -> float | None:
    if not isinstance(event, dict):
        return None
    cur = event
    for part in dotted.split('.'):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    if isinstance(cur, bool) or not isinstance(cur, (int, float)):
        try:
            cur = float(cur)
        except (TypeError, ValueError):
            return None
    return float(cur) if math.isfinite(cur) else None


def _eval_node(spec: dict, cache: _SampleCache, observed: dict[str, float | None], event=None) -> bool:
    if 'all' in spec:
        ok = True
        for clause in spec['all']:
            if not _eval_node(clause, cache, observed, event):
                ok = False
        return ok
    if 'any' in spec:
        ok = False
        for clause in spec['any']:
            if _eval_node(clause, cache, observed, event):
                ok = True
        return ok
    if 'not' in spec:
        return not _eval_node(spec['not'], cache, observed, event)
    if 'metric' in spec:
        name = spec['metric']
        val = cache.get(name)
        observed[name] = val
    elif 'field' in spec:
        name = spec['field']
        val = _read_event_field(event, name)
        observed[name] = val
    else:
        name = spec['path']
        val = _read_file_number(name)
        observed[name] = val
    if val is None:
        return False
    return bool(OPS[spec['op']](val, spec['value']))


def evaluate_when(
    when,
    *,
    read_roots=None,
    forbidden_roots=None,
    service=None,
    now: float | None = None,
    overrides: dict[str, float | None] | None = None,
    event=None,
) -> tuple[bool, dict[str, float | None]]:
    """Evaluate a validated condition tree and return ``(matched, observed_values)``."""
    spec = validate_when(when, read_roots=read_roots, forbidden_roots=forbidden_roots)
    cache = _SampleCache(service=service, now=now, overrides=overrides)
    observed: dict[str, float | None] = {}
    matched = _eval_node(spec, cache, observed, event=event)
    return matched, observed
