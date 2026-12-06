"""Observe exact native ChatGPT login errors using CointOS's durable source cursor."""
import contextlib
import hashlib
import json
from pathlib import Path
import sqlite3

from .sources import observation

ERROR_TEXT = 'This ChatGPT sign-in has expired or was revoked. Connect again.'


def _permitted(path, config):
    roots = config.get('read_roots')
    return (roots is None or any(path.is_relative_to(Path(root).expanduser().resolve()) for root in roots)) and not any(
        path.is_relative_to(Path(root).expanduser().resolve()) for root in config.get('forbidden_roots', []))


def _signature(path):
    result = []
    for candidate in (path, Path(str(path) + '-wal')):
        try:
            stat = candidate.stat()
            result.append([stat.st_ino, stat.st_size, stat.st_mtime_ns])
        except FileNotFoundError:
            result.append(None)
    return result


def poll(config, cursor, now):
    """Return metadata only; native message bodies and credentials never leave SQLite."""
    since = int(config.get('since_ms', (cursor or {}).get('since_ms', int(now * 1000))))
    previous = (cursor or {}).get('databases', {})
    following = {'since_ms': since, 'databases': {}}
    candidates = {Path(p).expanduser().resolve() for p in config.get('databases', [])}
    for root in config.get('instance_roots', []):
        root = Path(root).expanduser().resolve()
        if not _permitted(root, config) or not root.is_dir():
            continue
        # Do not descend into protected native stores while discovering workers.
        for child in root.iterdir():
            if _permitted(child.resolve(), config):
                candidates.add((child / 'data/opencode/opencode.db').resolve())
    probe = Path(config['probe_database']).expanduser().resolve() if config.get('probe_database') else None
    if probe:
        candidates.add(probe)
    observations = {}
    for path in sorted(candidates):
        if not _permitted(path, config) or not path.is_file():
            continue
        old = previous.get(str(path), {})
        signature = _signature(path)
        if old.get('signature') == signature and not old.get('error'):
            following['databases'][str(path)] = old
            continue
        after = max(since, int(old.get('after', since)))
        seen = set(old.get('seen', [])) if after == old.get('after') else set()
        current = {'after': after, 'seen': sorted(seen)}
        try:
            with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_message'").fetchone():
                    following['databases'][str(path)] = {**current, 'signature': signature}
                    continue
                exclude = ' AND NOT (time_updated=? AND id IN (' + ','.join('?' for _ in seen) + '))' if seen else ''
                args = [after, ERROR_TEXT, *([after, *sorted(seen)] if seen else [])]
                rows = db.execute("""SELECT id,session_id,time_updated FROM session_message
                    WHERE time_updated>=? AND
                    instr(CASE WHEN json_valid(data) THEN json_extract(data,'$.error') ELSE '' END,?)>0
                    """ + exclude + ' ORDER BY time_updated,id LIMIT 256', args).fetchall()
            for ident, session, updated in rows:
                if updated == after and ident in seen:
                    continue
                if updated > after:
                    after, seen = updated, set()
                seen.add(ident)
                occurrence = hashlib.sha256(json.dumps([session, ident, updated, path == probe]).encode()).hexdigest()
                payload = {'message': ERROR_TEXT, 'native_session': session, 'native_message': ident,
                           'updated_at_ms': updated, 'occurrence': occurrence, 'verification': path == probe}
                # A retained message may occur in several native stores. Its
                # observation has the same identity and payload in every copy.
                observations[occurrence] = observation('openai.sign_in_expired', payload, occurrence)
            current = {'after': after, 'seen': sorted(seen)}
            # A full page must be drained even when the database stays unchanged.
            if len(rows) < 256:
                current['signature'] = signature
        except (OSError, sqlite3.Error) as error:
            current = {**old, 'error': type(error).__name__}
            if old.get('error') != current['error']:
                key = hashlib.sha256(str(path).encode()).hexdigest() + ':' + current['error']
                observations[key] = observation('openai.auth_watch_failed',
                    {'database': str(path), 'error_type': current['error']}, key)
        following['databases'][str(path)] = current
    return list(observations.values()), following
