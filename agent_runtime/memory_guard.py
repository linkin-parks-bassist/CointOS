"""Active unified-RAM memory guard with structured shedding plans."""
from __future__ import annotations

from pathlib import Path
import time


DEFAULT_RESERVE_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse Linux /proc/meminfo text into byte counts for MemTotal and MemAvailable."""
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ':' not in line:
            continue
        key, rest = line.split(':', 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            amount = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else 'b'
        if unit == 'kb':
            amount *= 1024
        elif unit == 'mb':
            amount *= 1024 * 1024
        elif unit == 'gb':
            amount *= 1024 * 1024 * 1024
        values[key.strip()] = amount

    if 'MemTotal' not in values or 'MemAvailable' not in values:
        raise ValueError('meminfo missing required MemTotal or MemAvailable fields')

    return {
        'mem_total_bytes': values['MemTotal'],
        'mem_available_bytes': values['MemAvailable'],
    }


def read_meminfo(path: str | Path = '/proc/meminfo', reader=None) -> dict[str, int]:
    """Read MemTotal and MemAvailable bytes using /proc/meminfo or an injectable reader."""
    raw = reader() if reader is not None else Path(path).read_text(encoding='utf-8')
    if isinstance(raw, str):
        return parse_meminfo(raw)
    if isinstance(raw, dict):
        total = raw.get('mem_total_bytes', raw.get('MemTotal'))
        available = raw.get('mem_available_bytes', raw.get('MemAvailable'))
        if total is None or available is None:
            raise ValueError('meminfo dict missing mem_total_bytes or mem_available_bytes')
        return {
            'mem_total_bytes': int(total),
            'mem_available_bytes': int(available),
        }
    raise TypeError(f'Unsupported meminfo payload type: {type(raw).__name__}')


def _item_id(entry) -> str:
    if isinstance(entry, dict):
        value = entry.get('id', entry.get('key'))
        if value is None:
            raise ValueError(f'Shedding candidate missing id: {entry!r}')
        return str(value)
    return str(entry)


def _item_bytes(entry) -> int:
    if isinstance(entry, dict):
        for field in ('bytes', 'size_bytes', 'ram_bytes'):
            value = entry.get(field)
            if isinstance(value, (int, float)) and value > 0:
                return int(value)
    return 0


def evaluate_pressure(
    mem_available_bytes: int,
    reserve_bytes: int,
    snapshots=None,
    background_instances=None,
) -> dict:
    """Return a structured memory-pressure evaluation and ordered shedding plan."""
    available = int(mem_available_bytes)
    reserve = int(reserve_bytes)
    headroom_bytes = available - reserve

    if headroom_bytes >= 0:
        return {
            'ok': True,
            'pressure': 'normal',
            'headroom_bytes': headroom_bytes,
            'projected_headroom_bytes': headroom_bytes,
            'actions': [],
        }

    actions: list[dict] = []
    projected_headroom = headroom_bytes

    for snap in snapshots or ():
        actions.append({'action': 'shed_snapshot', 'id': _item_id(snap)})
        projected_headroom += _item_bytes(snap)
        if projected_headroom >= 0:
            break

    if projected_headroom < 0:
        for inst in background_instances or ():
            actions.append({'action': 'stop_instance', 'id': _item_id(inst)})
            projected_headroom += _item_bytes(inst)
            if projected_headroom >= 0:
                break

    if projected_headroom < 0:
        actions.append({'action': 'unload_model'})
        pressure = 'critical'
    else:
        pressure = 'high'

    return {
        'ok': False,
        'pressure': pressure,
        'headroom_bytes': headroom_bytes,
        'projected_headroom_bytes': projected_headroom,
        'actions': actions,
    }


class MemoryGuard:
    """Tracks unified-RAM pressure checks and safely executes shedding actions."""

    def __init__(
        self,
        reserve_bytes: int = DEFAULT_RESERVE_BYTES,
        meminfo_reader=None,
        meminfo_path: str | Path = '/proc/meminfo',
        history_limit: int = 100,
        clock=None,
    ):
        self.reserve_bytes = int(reserve_bytes)
        self._meminfo_reader = meminfo_reader
        self._meminfo_path = Path(meminfo_path)
        self._history_limit = max(1, int(history_limit))
        self._clock = clock or time.time

        self.last_check: dict | None = None
        self.pressure: str = 'normal'
        self.history: list[dict] = []

    def check(self, snapshots=None, background_instances=None) -> dict:
        """Read memory state, evaluate pressure, and record the latest check."""
        mem = read_meminfo(path=self._meminfo_path, reader=self._meminfo_reader)
        plan = evaluate_pressure(
            mem['mem_available_bytes'],
            self.reserve_bytes,
            snapshots=snapshots,
            background_instances=background_instances,
        )
        result = {
            'checked_at': float(self._clock()),
            'mem_total_bytes': mem['mem_total_bytes'],
            'mem_available_bytes': mem['mem_available_bytes'],
            'reserve_bytes': self.reserve_bytes,
            **plan,
        }
        self.last_check = result
        self.pressure = plan['pressure']
        return result

    def check_and_act(
        self,
        shed_snapshot_fn=None,
        stop_instance_fn=None,
        unload_model_fn=None,
        snapshots=None,
        background_instances=None,
    ) -> dict:
        """Evaluate memory pressure, safely execute shedding actions, and return telemetry."""
        report = self.check(snapshots=snapshots, background_instances=background_instances)
        executed: list[dict] = []
        errors: list[dict] = []

        handlers = {
            'shed_snapshot': shed_snapshot_fn,
            'stop_instance': stop_instance_fn,
            'unload_model': unload_model_fn,
        }

        for item in report['actions']:
            action = item['action']
            handler = handlers.get(action)
            if handler is None:
                record = {**item, 'status': 'skipped', 'reason': 'no_handler'}
                executed.append(record)
                continue
            try:
                if action == 'unload_model':
                    handler()
                else:
                    handler(item['id'])
                record = {**item, 'status': 'ok'}
                executed.append(record)
            except Exception as exc:  # noqa: BLE001
                err = {**item, 'status': 'error', 'error': str(exc)}
                executed.append(err)
                errors.append(err)

        telemetry = {
            **report,
            'executed': executed,
            'errors': errors,
        }

        if report['actions']:
            self.history.append({
                'checked_at': report['checked_at'],
                'pressure': report['pressure'],
                'headroom_bytes': report['headroom_bytes'],
                'executed': executed,
                'errors': errors,
            })
            if len(self.history) > self._history_limit:
                del self.history[:-self._history_limit]

        self.last_check = telemetry
        return telemetry

    def telemetry(self) -> dict:
        """Return a JSON-serializable summary of guard state and shedding history."""
        return {
            'pressure': self.pressure,
            'reserve_bytes': self.reserve_bytes,
            'last_check': dict(self.last_check) if self.last_check is not None else None,
            'history_count': len(self.history),
            'history': list(self.history),
        }
