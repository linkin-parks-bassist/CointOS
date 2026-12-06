"""Bounded central-credential rereads before the ordinary fallback sequence."""
import io
import json
import sqlite3
from unittest.mock import patch

import pytest

from cointos_scheduler import discovery, store, worker
from tests.scheduler.test_worker_recovery import _make_proc


def setup(tmp_path):
    root = store.initialize(tmp_path / 'state')
    canonical = tmp_path / 'main.db'
    directory = root / 'instances/child'
    directory.mkdir(parents=True)
    (directory / 'password').write_text('fixture')
    work = tmp_path / 'work'
    work.mkdir()
    worker_db = directory / 'data/opencode/opencode.db'
    worker_db.parent.mkdir(parents=True)
    for path in (canonical, worker_db):
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE credential (id text PRIMARY KEY, integration_id text, label text NOT NULL, '
                       'value text NOT NULL, connector_id text, method_id text, active integer, '
                       'time_created integer NOT NULL, time_updated integer NOT NULL)')
            db.execute("INSERT INTO credential VALUES ('c1','openai','Fixture','old',NULL,NULL,1,1,10)")
    backend = {'mode': 'opencode', 'location': 'hosted', 'provider': 'openai',
               'model': 'fixture', 'source_db': str(canonical)}
    config = {'poll_seconds': .001, 'max_retry_seconds': .01, 'backends': {
        'openai/fixture': backend,
        'github-copilot/fixture': {**backend, 'provider': 'github-copilot'},
        'other/fixture': {**backend, 'provider': 'other'},
    }}
    instance = {'id': 'child', 'backend': 'openai/fixture', 'state': 'failed', 'inference_blocked': True,
                'session': 'ses_child', 'lifetime': 'job', 'generation': 0,
                'station': {'directory': str(work), 'tools': []},
                'backend_fallbacks': ['github-copilot/fixture', 'other/fixture'],
                'credential_sync': {**discovery.credential_baseline(canonical, 'openai'), 'worker_db': str(worker_db)}}
    pending = {'id': 'input', 'instance': 'child', 'state': 'failed', 'mode': 'inject',
               'context': {'version': 1, 'instructions': 'Generated fixture.', 'history': [], 'wake': ''},
               'text': 'Complete the original task.', 'inference_failure': 'access_refused'}
    with store.transaction(root) as db:
        store.put(db, 'instances', 'child', instance)
        store.put(db, 'requests', 'input', pending)
    store.atomic_json(root / 'controller.json', {'url': 'http://fixture', 'config': config})
    return root, canonical, worker_db, config


def rotate(path, revision=20):
    with sqlite3.connect(path) as db:
        db.execute("UPDATE credential SET value=?,time_updated=? WHERE id='c1'", ('new-' + str(revision), revision))


def test_retries_with_newer_central_key_preserving_task_and_session(tmp_path):
    root, canonical, worker_db, config = setup(tmp_path)
    rotate(canonical)
    assert worker.retry_native_credentials(root, 'child', 'input', config)
    with sqlite3.connect(worker_db) as db:
        assert db.execute('SELECT value FROM credential').fetchone()[0] == 'new-20'
    with store.connect(root) as db:
        instance, pending = store.require(db, 'instances', 'child'), store.require(db, 'requests', 'input')
        assert instance['session'] == 'ses_child' and instance['backend'] == 'openai/fixture'
        assert not instance.get('inference_blocked')
        assert pending['state'] == 'interrupted' and pending['recovery']
        assert pending['text'] == 'Complete the original task.'
        assert pending['credential_refresh_attempts'] == 1


def test_same_key_gets_two_reads_not_two_more_inference_failures(tmp_path):
    root, _, _, config = setup(tmp_path)
    with patch.object(worker.time, 'sleep') as delay, patch.object(discovery, 'sync_credential', wraps=discovery.sync_credential) as sync:
        assert not worker.retry_native_credentials(root, 'child', 'input', config)
        assert not worker.retry_native_credentials(root, 'child', 'input', config)
    assert sync.call_count == 2
    delay.assert_called_once_with(.5)
    with store.connect(root) as db:
        assert store.require(db, 'instances', 'child')['inference_blocked']
        assert store.require(db, 'requests', 'input')['credential_refresh_attempts'] == 2


def test_second_read_can_observe_a_key_rotated_during_the_delay(tmp_path):
    root, canonical, _, config = setup(tmp_path)
    with patch.object(worker.time, 'sleep', side_effect=lambda _: rotate(canonical)):
        assert worker.retry_native_credentials(root, 'child', 'input', config)
    with store.connect(root) as db:
        assert store.require(db, 'requests', 'input')['credential_refresh_attempts'] == 2


@pytest.mark.parametrize('state', ['paused', 'stopped', 'deleted', 'complete', 'exhausted'])
def test_explicit_holds_never_resume_for_credential_repair(tmp_path, state):
    root, canonical, _, config = setup(tmp_path)
    rotate(canonical)
    with store.transaction(root) as db:
        instance = store.require(db, 'instances', 'child'); instance['state'] = state
        store.put(db, 'instances', 'child', instance)
    with patch.object(discovery, 'sync_credential') as sync:
        assert not worker.retry_native_credentials(root, 'child', 'input', config)
        sync.assert_not_called()


def test_pause_during_credential_read_is_preserved(tmp_path):
    root, canonical, _, config = setup(tmp_path)
    rotate(canonical)
    sync = discovery.sync_credential
    def pause(*args, **kwargs):
        with store.transaction(root) as db:
            instance = store.require(db, 'instances', 'child'); instance['state'] = 'paused'
            store.put(db, 'instances', 'child', instance)
        return sync(*args, **kwargs)
    with patch.object(discovery, 'sync_credential', side_effect=pause):
        assert not worker.retry_native_credentials(root, 'child', 'input', config)
    with store.connect(root) as db:
        assert store.require(db, 'instances', 'child')['state'] == 'paused'


@pytest.mark.parametrize('outcome,error_record', [
    ('new-key', 'assistant'), ('fallback', 'assistant'), ('exhausted', 'assistant'),
    ('new-key', 'idle'),
])
def test_worker_recovers_then_falls_back_only_when_needed(tmp_path, monkeypatch, outcome, error_record):
    root, canonical, _, config = setup(tmp_path)
    with store.transaction(root) as db:
        instance = store.require(db, 'instances', 'child')
        instance.update(state='idle'); instance.pop('inference_blocked')
        store.put(db, 'instances', 'child', instance)
        pending = store.require(db, 'requests', 'input'); pending.update(state='queued'); pending.pop('inference_failure')
        store.put(db, 'requests', 'input', pending)
    monkeypatch.setenv('COINTOS_SCHEDULER_INSTANCE_TOKEN', 'fixture')
    messages, launches, prompts, resumes = [], [], [], []
    def launch(directory, instance, *_):
        launches.append(instance['backend'])
        return _make_proc(lambda: False), 'http://fixture', {}
    def native(url, password, action, body=None, **kwargs):
        if action.endswith('/prompt'):
            prompts.append(body['id'])
            messages.append({'id': body['id'], 'type': 'user'})
            if error_record == 'idle':
                messages.append({'type': 'assistant', 'finish': 'tool-calls'})
            messages.append({'type': error_record, 'finish': 'error', 'error': 'Authentication refused: fixture'})
            if error_record == 'idle':
                messages.append({'type': 'idle'})  # Native can report success immediately after failure.
            if outcome == 'new-key': rotate(canonical)
        if action.endswith('/synthetic'):
            resumes.append(body)
            messages.append({'type': 'assistant', 'finish': 'stop', 'text': 'Complete.'} if outcome != 'exhausted'
                            else {'type': 'assistant', 'finish': 'error', 'error': 'Authentication refused: fixture'})
        if action.endswith('/export'):
            return {'data': {'info': {'id': 'ses_child'}, 'messages': list(messages)}}
        return {}
    events = b'data: {"type":"server.connected"}\n\ndata: {"type":"session.execution.succeeded","data":{"sessionID":"ses_child"}}\n\n'
    with patch.object(worker, 'launch', side_effect=launch), patch.object(worker, 'native', side_effect=native), \
         patch.object(worker, 'observe'), patch.object(worker.processes, 'stop'), \
         patch.object(worker.urllib.request, 'urlopen', side_effect=lambda *a, **k: io.BytesIO(events)), \
         patch.object(worker.time, 'sleep'):
        worker.work(root, 'child')
    with store.connect(root) as db:
        instance, pending = store.require(db, 'instances', 'child'), store.require(db, 'requests', 'input')
        assert pending['state'] == ('failed' if outcome == 'exhausted' else 'complete')
        assert pending['credential_refresh_attempts'] == (1 if outcome == 'new-key' else 2)
        assert instance['session'] == 'ses_child'
        assert len(store.instance_requests(db, 'child')) == 1
        assert not any('github-copilot' in str(event['data']) for event in store.events(db, 'child') if event['kind'] == 'backend.fallback')
    assert prompts == [worker.request_message_id('input')]
    assert len(resumes) == 1
    assert launches == ['openai/fixture', 'openai/fixture' if outcome == 'new-key' else 'other/fixture']
