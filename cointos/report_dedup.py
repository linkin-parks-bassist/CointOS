"""Result-announcement deduplication stored outside rolling message history."""
from __future__ import annotations

import time

from . import storage

REPORTED_KIND = 'reported_results'


def dedup_key(identity: str, location: str, milestone: str) -> str:
    """Compute a deterministic key for (identity, location, milestone)."""
    return storage.digest([str(identity), str(location), str(milestone)])


def record_or_check(
    db,
    *,
    identity: str,
    location: str,
    milestone: str,
    summary: str = '',
) -> dict:
    """Record a milestone announcement once; report duplicates with their original record."""
    key = dedup_key(identity, location, milestone)
    existing = storage.optional_get(db, REPORTED_KIND, key)
    if existing is not None:
        return {'duplicate': True, 'previous': existing}

    record = {
        'key': key,
        'identity': str(identity),
        'location': str(location),
        'milestone': str(milestone),
        'summary': str(summary),
        'recorded_at': time.time(),
    }
    storage.put(db, REPORTED_KIND, key, record)
    return {'duplicate': False, 'record': record}


def list_reported(db, identity: str | None = None) -> list[dict]:
    """List previously announced results, optionally filtered by identity."""
    records = storage.owned_objects(db, REPORTED_KIND, identity)
    return records
