"""Result-announcement deduplication stored outside rolling message history."""
from __future__ import annotations

import json
import time

from . import storage

REPORTED_KIND = 'reported_results'


def _ensure_schema(db) -> None:
    db.execute('CREATE TABLE IF NOT EXISTS objects(kind TEXT,id TEXT,body TEXT NOT NULL,PRIMARY KEY(kind,id))')


def _get(db, kind: str, key: str):
    _ensure_schema(db)
    row = db.execute('SELECT body FROM objects WHERE kind=? AND id=?', (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def _put(db, kind: str, key: str, value: dict) -> dict:
    _ensure_schema(db)
    db.execute(
        'INSERT INTO objects VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body',
        (kind, key, storage.canonical(value)),
    )
    return value


def _objects(db, kind: str) -> list[dict]:
    _ensure_schema(db)
    return [json.loads(row[0]) for row in db.execute('SELECT body FROM objects WHERE kind=? ORDER BY rowid', (kind,))]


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
    existing = _get(db, REPORTED_KIND, key)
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
    _put(db, REPORTED_KIND, key, record)
    return {'duplicate': False, 'record': record}


def list_reported(db, identity: str | None = None) -> list[dict]:
    """List previously announced results, optionally filtered by identity."""
    records = _objects(db, REPORTED_KIND)
    if identity is not None:
        records = [item for item in records if item.get('identity') == identity]
    return records
