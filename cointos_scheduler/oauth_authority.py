"""Opt-in, fail-closed OAuth refresh authority for native OpenCode plugins.

This is not enabled by credential mirroring. Every consumer of an enrolled token
family must delegate refresh here before enrollment is safe.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import urllib.request
import uuid


METHOD = 'chatgpt-token-sharing'
ENDPOINT = 'https://auth.openai.com/api/accounts/oauth/token'
RESOURCE = 'https://api.openai.com/v1'


class AuthorityError(Exception):
    """Only fixed, nonsecret reason codes may cross the subprocess boundary."""


def _validate(value):
    if not isinstance(value, dict) or value.get('type') != 'oauth' or value.get('methodID') != METHOD:
        raise AuthorityError('unsupported-credential')
    metadata = value.get('metadata')
    if not isinstance(metadata, dict) or not isinstance(metadata.get('clientID'), str) or not metadata['clientID']:
        raise AuthorityError('missing-client-id')
    if any(not isinstance(value.get(k), str) or not value[k] for k in ('refresh', 'access')):
        raise AuthorityError('invalid-token-shape')
    expiry = value.get('expires')
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry) or expiry <= 0:
        raise AuthorityError('invalid-expiry')
    return value


def _alias(value):
    _validate(value)
    # Lineage keys are never logged. A native cache may have older access tokens.
    identity = [value['methodID'], value['metadata']['clientID'], value['refresh']]
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


class Authority:
    def __init__(self, database):
        self.path = Path(database).absolute()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = self.path.parent.stat()
        if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
            raise AuthorityError('authority-directory-not-private')
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            stat = os.fstat(fd)
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                raise AuthorityError('authority-file-not-private')
        finally:
            os.close(fd)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account (
                    id TEXT PRIMARY KEY, epoch TEXT NOT NULL, generation INTEGER NOT NULL,
                    value TEXT NOT NULL, attempt TEXT
                );
                CREATE TABLE IF NOT EXISTS lineage (
                    digest TEXT PRIMARY KEY, account TEXT NOT NULL, epoch TEXT NOT NULL
                );
            """)

    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        return contextlib.closing(_Connection(db))

    def enroll(self, account, credential, *, expected_epoch=None, expected_generation=None):
        """Explicit enrollment/re-login, never implicit adoption from a worker.

        Replacing an account rotates its epoch, invalidating all old cache aliases.
        The caller must supply both previous epoch and generation for replacement.
        """
        if not isinstance(account, str) or not account:
            raise AuthorityError('missing-account')
        digest = _alias(credential)
        epoch = uuid.uuid4().hex
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM account WHERE id=?', (account,)).fetchone()
            if old:
                if old['epoch'] != expected_epoch or old['generation'] != expected_generation:
                    raise AuthorityError('enrollment-cas-conflict')
            elif expected_epoch is not None or expected_generation is not None:
                raise AuthorityError('enrollment-cas-conflict')
            known = db.execute('SELECT * FROM lineage WHERE digest=?', (digest,)).fetchone()
            if known:
                # Reusing a previous refresh secret could re-enable an ambiguous attempt.
                raise AuthorityError('token-family-already-enrolled')
            db.execute('INSERT OR REPLACE INTO account VALUES(?,?,?,?,NULL)',
                       (account, epoch, 0, _encode(credential)))
            db.execute('INSERT INTO lineage VALUES(?,?,?)', (digest, account, epoch))
            db.commit()
        return {'epoch': epoch, 'generation': 0}

    @contextlib.contextmanager
    def _lock(self, timeout):
        # A separate lock inode survives SQLite connections and process crashes.
        fd = os.open(str(self.path) + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            stat = os.fstat(fd)
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                raise AuthorityError('authority-lock-not-private')
            end = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise AuthorityError('authority-busy') from None
                    time.sleep(.01)
            yield
        finally:
            os.close(fd)

    def refresh(self, cached, *, exchange=None, now=None, lock_timeout=25):
        """Resolve a known token lineage and refresh its current generation once.

        A committed attempt marker precedes network I/O. Any uncertain outcome,
        including process death, leaves that marker intact and blocks redemption.
        A fresh explicit enrollment is the only recovery API.
        """
        digest = _alias(cached)
        clock = now or (lambda: time.time() * 1000)
        with self._lock(lock_timeout):
            with self._db() as db:
                db.execute('BEGIN IMMEDIATE')
                lineage = db.execute('SELECT * FROM lineage WHERE digest=?', (digest,)).fetchone()
                if not lineage:
                    raise AuthorityError('unenrolled-token-family')
                row = db.execute('SELECT * FROM account WHERE id=?', (lineage['account'],)).fetchone()
                if not row or lineage['epoch'] != row['epoch']:
                    raise AuthorityError('retired-account-epoch')
                if row['attempt']:
                    raise AuthorityError('refresh-outcome-unknown-reenroll')
                current = _validate(json.loads(row['value']))
                if current['expires'] > clock() + 30_000:
                    return current
                attempt = uuid.uuid4().hex
                db.execute('UPDATE account SET attempt=? WHERE id=?', (attempt, row['id']))
                db.commit()  # Durable BEFORE the one non-idempotent redemption.

            try:
                updated = _validate((exchange or exchange_openai)(current))
                if (updated['methodID'], updated['metadata']['clientID']) != (
                        current['methodID'], current['metadata']['clientID']):
                    raise AuthorityError('refresh-identity-changed')
                if updated['expires'] <= clock() + 30_000:
                    raise AuthorityError('refresh-returned-expired-token')
                with self._db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    published = db.execute(
                        'UPDATE account SET value=?,generation=generation+1,attempt=NULL '
                        'WHERE id=? AND epoch=? AND generation=? AND attempt=?',
                        (_encode(updated), row['id'], row['epoch'], row['generation'], attempt))
                    if published.rowcount != 1:
                        raise AuthorityError('refresh-publication-cas-conflict')
                    new_digest = _alias(updated)
                    known = db.execute('SELECT * FROM lineage WHERE digest=?', (new_digest,)).fetchone()
                    if known and (known['account'], known['epoch']) != (row['id'], row['epoch']):
                        raise AuthorityError('refresh-lineage-conflict')
                    db.execute('INSERT OR IGNORE INTO lineage VALUES(?,?,?)',
                               (new_digest, row['id'], row['epoch']))
                    db.commit()
                return updated
            except AuthorityError:
                raise
            except BaseException:
                # Never include transport exception text: it can contain secrets.
                raise AuthorityError('refresh-outcome-unknown-reenroll') from None


class _Connection:
    """Closing context which rolls back unfinished transactions."""
    def __init__(self, db):
        self.db = db

    def __getattr__(self, name):
        return getattr(self.db, name)

    def close(self):
        self.db.close()


def exchange_openai(current):
    """Native v2.4.1 token-sharing protocol; intentionally no retries."""
    from urllib.parse import urlencode
    body = urlencode({
        'grant_type': 'refresh_token', 'client_id': current['metadata']['clientID'],
        'refresh_token': current['refresh'], 'resource': RESOURCE,
    }).encode()
    request = urllib.request.Request(ENDPOINT, data=body, headers={
        'Content-Type': 'application/x-www-form-urlencoded',
        'User-Agent': 'CointOS-OpenCode-OAuth-Authority/1',
    })
    # urllib follows redirects by default, which could disclose a refresh secret.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(request, timeout=20) as response:
        raw = response.read(1_048_577)
    if len(raw) > 1_048_576:
        raise AuthorityError('refresh-response-too-large')
    token = json.loads(raw)
    expires_in = token.get('expires_in', 3600)
    if isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)) or not math.isfinite(expires_in):
        raise AuthorityError('invalid-refresh-response')
    metadata = dict(current['metadata'])
    if 'scope' in token:
        if not isinstance(token['scope'], str):
            raise AuthorityError('invalid-refresh-response')
        metadata['scopes'] = token['scope'].split()
    return {**current, 'access': token.get('access_token'), 'refresh': token.get('refresh_token'),
            'expires': time.time() * 1000 + expires_in * 1000, 'metadata': metadata}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('operation', choices=['refresh', 'enroll'])
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(1_048_577)
        if len(raw) > 1_048_576:
            raise AuthorityError('input-too-large')
        payload = json.loads(raw)
        authority = Authority(args.database)
        if args.operation == 'refresh':
            output = authority.refresh(payload)
        else:
            output = authority.enroll(**payload)
        print(_encode(output))
        return 0
    except AuthorityError as error:
        print(str(error), file=sys.stderr)
    except BaseException:
        print('authority-operation-failed', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
