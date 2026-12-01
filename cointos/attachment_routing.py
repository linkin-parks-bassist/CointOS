"""Standing captionless attachment routing rules and delivery receipts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import storage

RULES_KIND = 'attachment_routes'
RECEIPTS_KIND = 'attachment_route_receipts'
_CHUNK_SIZE = 65536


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


def _safe_filename(name: str, fallback: str = 'attachment.bin') -> str:
    base = os.path.basename((name or '').replace('\\', '/')).strip()
    base = re.sub(r'[\x00-\x1f/\\]+', '_', base).lstrip('.')
    return base or fallback


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _is_captionless(message: dict | None) -> bool:
    if not isinstance(message, dict):
        return True
    caption = message.get('caption')
    text = message.get('text')
    return not ((isinstance(caption, str) and caption.strip()) or (isinstance(text, str) and text.strip()))


def _copy_atomic_unique(source: Path, dest_dir: Path, filename: str, expected_sha256: str | None) -> tuple[Path, str]:
    if not source.is_file():
        raise FileNotFoundError(f'staged source missing: {source}')
    source_sha = expected_sha256 or _sha256_file(source)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_filename(filename or source.name)
    stem = Path(safe_name).stem
    suffix = Path(safe_name).suffix

    fd, raw_tmp = tempfile.mkstemp(prefix='.route_', dir=dest_dir)
    tmp_path = Path(raw_tmp)
    try:
        digest = hashlib.sha256()
        with os.fdopen(fd, 'wb') as out, source.open('rb') as src:
            while chunk := src.read(_CHUNK_SIZE):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        actual_sha = digest.hexdigest()
        if actual_sha != source_sha:
            raise ValueError(f'sha256 mismatch: expected {source_sha}, got {actual_sha}')

        counter = 0
        while True:
            candidate = dest_dir / (safe_name if counter == 0 else f'{stem}_{counter}{suffix}')
            try:
                os.link(tmp_path, candidate)
                return candidate, actual_sha
            except FileExistsError:
                counter += 1
    finally:
        tmp_path.unlink(missing_ok=True)


def add_rule(
    db,
    *,
    rule_id: str,
    identity: str,
    destination: str | os.PathLike,
    kinds: list[str] | tuple[str, ...] | set[str] | None = None,
    match_captionless_only: bool = True,
) -> dict:
    """Create or replace a standing attachment routing rule."""
    if not rule_id or not identity:
        raise ValueError('rule_id and identity are required')
    now = time.time()
    existing = _get(db, RULES_KIND, rule_id)
    normalized_kinds = sorted({str(k).lower() for k in kinds}) if kinds is not None else None
    rule = {
        'id': rule_id,
        'rule_id': rule_id,
        'identity': str(identity),
        'destination': str(Path(destination).expanduser().resolve()),
        'kinds': normalized_kinds,
        'match_captionless_only': bool(match_captionless_only),
        'enabled': True,
        'created_at': existing['created_at'] if existing else now,
        'updated_at': now,
    }
    return _put(db, RULES_KIND, rule_id, rule)


def stop_rule(db, rule_id: str, identity: str | None = None) -> dict:
    """Disable an existing attachment routing rule."""
    rule = _get(db, RULES_KIND, rule_id)
    if rule is None or (identity is not None and rule.get('identity') != identity):
        raise KeyError(f'attachment route {rule_id} not found')
    now = time.time()
    updated = {**rule, 'enabled': False, 'stopped_at': now, 'updated_at': now}
    return _put(db, RULES_KIND, rule_id, updated)


def list_rules(db, identity: str | None = None) -> list[dict]:
    """List standing routing rules, optionally filtered by identity."""
    rules = _objects(db, RULES_KIND)
    if identity is not None:
        rules = [rule for rule in rules if rule.get('identity') == identity]
    return rules


def status(db, identity: str | None = None) -> dict:
    """Return routing rules and delivery receipts."""
    rules = list_rules(db, identity=identity)
    receipts = _objects(db, RECEIPTS_KIND)
    if identity is not None:
        receipts = [item for item in receipts if item.get('identity') == identity]
    return {'rules': rules, 'receipts': receipts}


def route_staged(
    db,
    identity: str,
    message: dict | None,
    staged_attachments: list[dict],
    *,
    event_id: str,
) -> dict:
    """Route staged attachments matching enabled rules for identity."""
    captionless = _is_captionless(message)
    rules = [r for r in list_rules(db, identity=identity) if r.get('enabled')]
    receipts: list[dict] = []

    for rule in rules:
        if rule.get('match_captionless_only', True) and not captionless:
            continue
        allowed_kinds = set(rule['kinds']) if rule.get('kinds') is not None else None
        dest_dir = Path(rule['destination'])

        for attachment in staged_attachments:
            kind = str(attachment.get('kind') or '').lower()
            if allowed_kinds is not None and kind not in allowed_kinds:
                continue

            source = Path(attachment.get('path', ''))
            filename = attachment.get('filename') or source.name
            expected_sha = attachment.get('sha256')
            now = time.time()
            receipt_id = storage.identifier('rcpt')
            try:
                dest_path, actual_sha = _copy_atomic_unique(source, dest_dir, filename, expected_sha)
                receipt = {
                    'id': receipt_id,
                    'rule_id': rule['rule_id'],
                    'identity': identity,
                    'event_id': event_id,
                    'kind': kind,
                    'file_id': attachment.get('file_id'),
                    'file_unique_id': attachment.get('file_unique_id'),
                    'filename': filename,
                    'source_path': str(source),
                    'destination_dir': str(dest_dir),
                    'destination_path': str(dest_path),
                    'sha256': actual_sha,
                    'status': 'delivered',
                    'error': None,
                    'attempts': 1,
                    'created_at': now,
                    'updated_at': now,
                }
            except Exception as exc:
                receipt = {
                    'id': receipt_id,
                    'rule_id': rule['rule_id'],
                    'identity': identity,
                    'event_id': event_id,
                    'kind': kind,
                    'file_id': attachment.get('file_id'),
                    'file_unique_id': attachment.get('file_unique_id'),
                    'filename': filename,
                    'source_path': str(source),
                    'destination_dir': str(dest_dir),
                    'destination_path': None,
                    'sha256': expected_sha,
                    'status': 'failed',
                    'error': str(exc),
                    'attempts': 1,
                    'created_at': now,
                    'updated_at': now,
                }
            _put(db, RECEIPTS_KIND, receipt_id, receipt)
            receipts.append(receipt)

    return {'routed': any(r['status'] == 'delivered' for r in receipts), 'receipts': receipts}


def retry_failed(db, identity: str | None = None) -> dict:
    """Retry failed delivery receipts whose staged source file still exists."""
    receipts = _objects(db, RECEIPTS_KIND)
    if identity is not None:
        receipts = [item for item in receipts if item.get('identity') == identity]

    updated: list[dict] = []
    delivered = 0
    failed = 0
    skipped = 0

    for receipt in receipts:
        if receipt.get('status') != 'failed':
            continue
        source = Path(receipt.get('source_path') or '')
        if not source.is_file():
            skipped += 1
            continue

        dest_dir = Path(receipt['destination_dir'])
        filename = receipt.get('filename') or source.name
        now = time.time()
        attempts = int(receipt.get('attempts') or 1) + 1
        try:
            dest_path, actual_sha = _copy_atomic_unique(source, dest_dir, filename, receipt.get('sha256'))
            new_receipt = {
                **receipt,
                'destination_path': str(dest_path),
                'sha256': actual_sha,
                'status': 'delivered',
                'error': None,
                'attempts': attempts,
                'updated_at': now,
            }
            delivered += 1
        except Exception as exc:
            new_receipt = {
                **receipt,
                'status': 'failed',
                'error': str(exc),
                'attempts': attempts,
                'updated_at': now,
            }
            failed += 1
        _put(db, RECEIPTS_KIND, receipt['id'], new_receipt)
        updated.append(new_receipt)

    return {
        'retried': len(updated),
        'delivered': delivered,
        'failed': failed,
        'skipped': skipped,
        'receipts': updated,
    }
