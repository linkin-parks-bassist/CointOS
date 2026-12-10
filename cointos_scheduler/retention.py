"""Reclaim terminal instance scratch so scheduler disk use stays bounded.

Every instance keeps a private workspace under ``<root>/instances/<id>``. A
worker writes agent scratch into ``tmp/`` and regenerable tool state into
``cache/``. Those subtrees are never read after the instance reaches a terminal
state, but nothing used to remove them, so a host accumulated 47 GiB of dead
workspace across a few hundred finished sessions.

The retained records (``records`` rows, ``transcript.json`` and ``data/``) are
left in place: this only reclaims the disposable subtrees. A worker that still
holds ``owner.lock`` is never touched, so a concurrent restart cannot lose live
scratch.
"""

import contextlib
import fcntl
import os
import shutil
import sqlite3
import time
from pathlib import Path

TERMINAL_STATES = ('stopped', 'deleted', 'exhausted', 'complete')
PRUNABLE_SUBTREES = ('tmp', 'cache')
DEFAULT_GRACE_SECONDS = 3600.0


def _instances(root):
    """Read instance id/state/pid without taking a write lock."""
    database = (Path(root) / 'state.sqlite3').resolve()
    uri = database.as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        rows = db.execute(
            "SELECT id, json_extract(body,'$.state'), json_extract(body,'$.pid'),"
            " json_extract(body,'$.exhausted'), json_extract(body,'$.created_at'),"
            " json_extract(body,'$.inference_blocked')"
            " FROM records WHERE kind='instances'")
        return [dict(zip(('id', 'state', 'pid', 'exhausted', 'created_at', 'inference_blocked'), row))
                for row in rows]
    finally:
        db.close()


def _busy(directory):
    """True when a worker still holds the instance's owner lock."""
    lock = directory / 'owner.lock'
    if not lock.exists():
        return False
    try:
        handle = lock.open('a+')
    except OSError:
        return True
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


def _size(path):
    total = 0
    for entry in os.scandir(path):
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                total += _size(entry.path)
            else:
                total += entry.stat(follow_symlinks=False).st_blocks * 512
        except OSError:
            continue
    return total


def prune_terminal_workspaces(root, *, now=None, grace_seconds=DEFAULT_GRACE_SECONDS,
                              apply=True):
    """Remove disposable subtrees of long-terminal instances.

    ``apply=False`` reports what would be removed. Returns a summary with the
    instance ids pruned, subtrees removed and the allocated bytes reclaimed.
    """
    root = Path(root)
    instances_root = root / 'instances'
    now = time.time() if now is None else now
    summary = {'scanned': 0, 'skipped': [], 'pruned': [], 'bytes': 0}
    if not instances_root.is_dir():
        return summary
    for instance in _instances(root):
        ident = instance.get('id')
        if not ident:
            continue
        # A recorded pid is the last worker's, not proof of a live worker; the
        # owner lock below is the authoritative liveness guard.
        if instance.get('state') not in TERMINAL_STATES and not instance.get('exhausted'):
            continue
        if instance.get('inference_blocked'):
            continue
        directory = instances_root / ident
        if directory.is_symlink() or not directory.is_dir():
            continue
        summary['scanned'] += 1
        try:
            last = max(float(instance.get('created_at') or 0), directory.stat().st_mtime)
        except OSError:
            continue
        if now - last < grace_seconds:
            summary['skipped'].append(ident)
            continue
        if _busy(directory):
            summary['skipped'].append(ident)
            continue
        removed = 0
        dropped = []
        for name in PRUNABLE_SUBTREES:
            target = directory / name
            if target.is_symlink() or not target.is_dir():
                continue
            try:
                if Path(os.path.realpath(target)).parent != Path(os.path.realpath(directory)):
                    continue
            except OSError:
                continue
            freed = _size(target)
            if apply:
                shutil.rmtree(target, ignore_errors=True)
                if target.exists():
                    continue
            removed += freed
            dropped.append(name)
        if dropped:
            summary['pruned'].append({'id': ident, 'subtrees': dropped, 'bytes': removed})
            summary['bytes'] += removed
    return summary


def maintain(root, *, interval=1800.0, state=None, now=None):
    """Throttled hook for the scheduler's maintain loop."""
    state = {} if state is None else state
    now = time.time() if now is None else now
    if now - float(state.get('last_prune') or 0) < interval:
        return None
    state['last_prune'] = now
    return prune_terminal_workspaces(root, now=now)
