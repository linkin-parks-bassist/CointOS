import json
from pathlib import Path
import sqlite3

from cointos import openai_auth_source as source


def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE session_message (id TEXT PRIMARY KEY,session_id TEXT,time_updated INTEGER,data TEXT)')
    return path


def message(path, ident='msg_error', updated=1001, *, error=None, text=None):
    value = {'error': {'type': 'provider.auth', 'message': source.ERROR_TEXT} if error is None else error}
    if text:
        value['text'] = text
    with sqlite3.connect(path) as db:
        db.execute('INSERT OR REPLACE INTO session_message VALUES (?,?,?,?)',
                   (ident, 'ses_generated', updated, json.dumps(value)))


def test_exact_error_wakes_once_and_never_exports_the_record_body(tmp_path):
    path = database(tmp_path / 'native.db')
    config = {'databases': [str(path)], 'since_ms': 1000}
    message(path, updated=999)  # Historical incidents must not wake on installation.
    events, cursor = source.poll(config, None, 1)
    assert not events
    message(path, text='private generated content; never export')
    events, cursor = source.poll(config, cursor, 2)
    assert len(events) == 1 and events[0]['type'] == 'openai.sign_in_expired'
    assert 'private generated' not in json.dumps(events)
    assert events[0]['payload']['message'] == source.ERROR_TEXT
    assert not events[0]['payload']['verification']
    assert source.poll(config, cursor, 3)[0] == []
    message(path, ident='msg_quoted', error={}, text=source.ERROR_TEXT)
    message(path, ident='msg_other', error={'message': 'Other authorization error'})
    assert source.poll(config, cursor, 4)[0] == []


def test_restart_new_databases_and_duplicate_native_copies(tmp_path):
    root = tmp_path / 'instances'
    root.mkdir()
    config = {'instance_roots': [str(root)], 'since_ms': 1000}
    _, cursor = source.poll(config, None, 1)
    path = database(root / 'worker/data/opencode/opencode.db')
    message(path)
    events, cursor = source.poll(config, cursor, 2)
    replay, _ = source.poll(config, json.loads(json.dumps(cursor)), 3)
    assert len(events) == 1 and not replay
    copy = database(root / 'retained-copy/data/opencode/opencode.db')
    message(copy)
    duplicate, cursor = source.poll(config, cursor, 4)
    assert duplicate == events  # Stable publication ID/payload: CointOS replays acceptance.
    message(path, updated=1002)
    recurrence, _ = source.poll(config, cursor, 5)
    assert len(recurrence) == 1 and recurrence[0]['key'] != events[0]['key']


def test_wal_changes_probe_label_and_protected_stores(tmp_path):
    root = tmp_path / 'instances'
    denied = database(root / 'private/data/opencode/opencode.db')
    probe = database(tmp_path / 'probe.db')
    message(denied)
    config = {'instance_roots': [str(root)], 'probe_database': str(probe), 'since_ms': 1000,
              'forbidden_roots': [str(root / 'private')]}
    with sqlite3.connect(probe) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        _, cursor = source.poll(config, None, 1)
        message(probe)
        events, _ = source.poll(config, cursor, 2)
    assert len(events) == 1 and events[0]['payload']['verification']
    assert str(denied) not in json.dumps(cursor)
    config['read_roots'] = [str(root)]
    assert not source.poll(config, None, 3)[0]


def test_full_pages_with_same_timestamp_are_drained_without_new_commits(tmp_path):
    path = database(tmp_path / 'native.db')
    config = {'databases': [str(path)], 'since_ms': 1000}
    with sqlite3.connect(path) as db:
        db.executemany('INSERT INTO session_message VALUES (?,?,?,?)',
                       [(f'msg_{i:04}', 'ses_generated', 1001, json.dumps({'error': source.ERROR_TEXT})) for i in range(300)])
    first, cursor = source.poll(config, None, 2)
    second, cursor = source.poll(config, cursor, 3)
    third, _ = source.poll(config, cursor, 4)
    assert len(first) == 256 and len(second) == 44 and not third


def test_one_broken_database_does_not_hide_other_incidents(tmp_path):
    broken = tmp_path / 'broken.db'
    broken.write_text('generated corrupt database')
    good = database(tmp_path / 'native.db')
    message(good)
    config = {'databases': [str(broken), str(good)], 'since_ms': 1000}
    events, cursor = source.poll(config, None, 2)
    assert {ev['type'] for ev in events} == {'openai.sign_in_expired', 'openai.auth_watch_failed'}
    assert not source.poll(config, cursor, 3)[0]
