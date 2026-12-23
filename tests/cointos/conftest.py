"""Synthetic fixtures for event scenarios with many transactions or agents."""
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from cointos import knowledge, storage


@pytest.fixture
def event_connections(monkeypatch):
    """Reuse idle SQLite handles within one event scenario, keeping real WAL transactions.

    A nested reader or writer always gets a separate connection. Worker threads
    and scheduler databases keep their normal independent connections.
    """
    owner = threading.get_ident()
    idle = {}

    class EventConnection(sqlite3.Connection):
        def close(self):
            if self.path not in idle:
                self.rollback()
                idle[self.path] = self
            elif idle[self.path] is not self:
                super().close()

    def checkout(path, **kwargs):
        if threading.get_ident() != owner or '?mode=ro' in str(path):
            return sqlite3.connect(path, **kwargs)
        from pathlib import Path
        from urllib.parse import unquote, urlsplit
        database = path
        if kwargs.get('uri'):
            path = Path(unquote(urlsplit(database).path))
        db = idle.pop(path, None)
        if db is not None:
            if path.exists() and path.stat().st_ino == db.inode:
                return db
            sqlite3.Connection.close(db)
        db = sqlite3.connect(database, factory=EventConnection, **kwargs)
        db.path = path
        db.inode = path.stat().st_ino
        return db

    monkeypatch.setattr(storage, 'sqlite3', SimpleNamespace(connect=checkout, Row=sqlite3.Row))
    yield
    for db in idle.values():
        sqlite3.Connection.close(db)


@pytest.fixture
def persona_only(monkeypatch):
    """Keep the real persona for message and hold tests without migrating KT procedures."""
    def fake_bootstrap(directory, text='', global_tree=None):
        leaf = Path(directory) / '.knowledge/where/am/i.md'
        leaf.parent.mkdir(parents=True, exist_ok=True)
        if not leaf.exists():
            leaf.write_text(text or 'generated identity')

    def fake_startup(directory, config, global_tree=None):
        leaf = Path(directory) / '.knowledge/where/am/i.md'
        return leaf.read_text() if leaf.exists() else ''

    monkeypatch.setattr(knowledge, 'bootstrap', fake_bootstrap)
    monkeypatch.setattr(knowledge, 'startup', fake_startup)
