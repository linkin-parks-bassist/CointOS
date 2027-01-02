"""Single authority for the user's active interaction station and notification routing."""
import contextlib
import sqlite3
import time

from . import storage as dbs

KIND = 'interaction_station'
ID = 'active'
REASONS = ('open', 'focus', 'send', 'manual')


def _station(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('interaction station must be a non-empty string')
    return value.strip()


def claim(root, station, reason='open', now=None, capabilities=None):
    """Record the active interaction station in the existing objects store."""
    station = _station(station)
    if reason not in REASONS:
        raise ValueError('interaction station reason must be one of ' + ', '.join(REASONS))
    if capabilities is not None and not isinstance(capabilities, (list, tuple)):
        raise ValueError('interaction station capabilities must be a list')
    record = {
        'station': station,
        'updated_at': float(time.time() if now is None else now),
        'reason': reason,
        'capabilities': list(capabilities) if capabilities is not None else [],
    }
    with dbs.transaction(root) as db:
        dbs.put(db, KIND, ID, record)
    return record


def current(root):
    """Return the active station record, or None before any station is claimed."""
    try:
        with contextlib.closing(dbs.reader(root)) as db:
            return dbs.get(db, KIND, ID)
    except (sqlite3.OperationalError, OSError):
        return None


def allows(record, station, *, is_alarm=False):
    """Route a notification using an already-read station record.

    Alarms are never suppressed. Before any station is claimed the default is
    open so notifications work out of the box.
    """
    if is_alarm:
        return True
    if record is None:
        return True
    return record.get('station') == station


def should_notify(root, station, *, is_alarm=False):
    """Whether a notification for `station` should be delivered."""
    if is_alarm:
        return True
    return allows(current(root), station)
