import io
import hashlib
import json
import sqlite3
from unittest.mock import patch

from cointos import health_telegram as bridge


def source():
    return dict(id='health.telegram', bot='test-bot', allowed_users=[42], allowed_chats=[42],
                stream='telegram.health.inbox', enabled=True)


def payload(text='please resolve prevention', quote='[health-sidecar] Prevention remains unresolved'):
    return {'bot': 'test-bot', 'message': {'text': text, 'from': {'id': 42}, 'chat': {'id': 42},
            'message_id': 13, 'reply_to_message': {'text': quote, 'from': {'is_bot': True}}}}


def test_addressed_replies_commands_and_authorization():
    assert bridge.addressed_message(payload(), source())['text'] == 'please resolve prevention'
    assert bridge.addressed_message(payload('/health fix it', ''), source())['text'] == 'fix it'
    assert bridge.addressed_message(payload('ordinary conversation', ''), source()) is None
    for field in ('allowed_users', 'allowed_chats'):
        config = source()
        config[field] = [99]
        assert bridge.addressed_message(payload(), config) is None
    spoof = payload()
    spoof['message']['reply_to_message']['from']['is_bot'] = False
    assert bridge.addressed_message(spoof, source()) is None


def test_poll_routes_health_away_from_ordinary_agent():
    observations = [{'type': 'telegram.message', 'payload': {**payload(), 'route': 'bound'}}]
    with patch('cointos.sources.telegram', return_value=(observations, {'offset': 14})):
        result, cursor = bridge.poll(source(), {}, 0)
    assert result[0]['payload']['route'] == 'health-sidecar'
    assert cursor == {'offset': 14}


def test_durable_collection_checks_publisher_and_replay(tmp_path):
    database = tmp_path / 'events.sqlite3'
    with sqlite3.connect(database) as db:
        db.executescript('CREATE TABLE objects(kind TEXT,body TEXT); CREATE TABLE events(seq INTEGER,id TEXT,stream TEXT,type TEXT,payload TEXT,publisher TEXT);')
        db.execute('INSERT INTO objects VALUES (?,?)', ('sources', json.dumps(source())))
        for seq, publisher in [(1, 'source:health.telegram'), (2, 'agent:spoof')]:
            db.execute('INSERT INTO events VALUES (?,?,?,?,?,?)',
                       (seq, f'event{seq}', source()['stream'], 'telegram.message', json.dumps(payload()), publisher))
    bridge.save(tmp_path / 'telegram-cursor.json', {'after': 0})
    with patch.object(bridge.health, 'DEFAULT_BOT', 'test-bot'):
        bridge.collect_once(tmp_path, database)
        bridge.collect_once(tmp_path, database)
    queued = list((tmp_path / 'telegram-inbox').glob('*.json'))
    assert len(queued) == 1
    assert json.loads(queued[0].read_text())['quote'].endswith('Prevention remains unresolved')
    assert json.loads((tmp_path / 'telegram-cursor.json').read_text())['after'] == 2


def test_transcript_and_hook_text_stay_internal(tmp_path):
    request = {**bridge.addressed_message(payload(), source()), 'id': 'event1'}
    output = '\n'.join(json.dumps({'type': 'text', 'sessionID': 'ses_reply', 'part': {'text': text}})
                       for text in ('I verified the repair.', 'No leaf-worthy knowledge changed.')) + '\n'
    process = type('Process', (), {'stdout': io.StringIO(output), 'wait': lambda self: 0})()
    with patch.object(bridge.subprocess, 'Popen', return_value=process) as launch, \
         patch.object(bridge.health, 'DEFAULT_DIAG_MODEL', 'opencode/gemini-4-neon'), \
         patch.object(bridge.health, 'send_telegram') as send:
        answer = bridge.chat_once(request, tmp_path)
    command = launch.call_args.args[0]
    assert 'opencode/gemini-4-neon' in command
    assert '--session' not in command
    assert 'Prevention remains unresolved' in command[-1]
    assert 'please resolve prevention' in command[-1]
    assert answer == 0
    send.assert_not_called()
    assert '--send-request event1 --text' in command[-1]
    assert 'automatically' not in command[-1]
    assert bridge.health.diagnostic_sessions(tmp_path)[0]['session_id'] == 'ses_reply'


def test_completion_is_silent_and_never_reexecutes_done(tmp_path):
    request = {**bridge.addressed_message(payload(), source()), 'id': 'event1', 'status': 'pending'}
    bridge.save(tmp_path / 'telegram-inbox' / 'request.json', request)
    with patch.object(bridge, 'chat_once', return_value=0) as run, \
         patch.object(bridge.health, 'send_telegram', return_value={'ok': True}) as send:
        bridge.drain(tmp_path)
        bridge.drain(tmp_path)
    run.assert_called_once()
    send.assert_not_called()
    assert json.loads((tmp_path / 'telegram-inbox' / 'request.json').read_text())['status'] == 'done'


def test_only_explicit_send_invocation_delivers_to_origin_chat(tmp_path):
    request = {**bridge.addressed_message(payload(), source()), 'id': 'event1', 'status': 'running'}
    path = tmp_path / 'telegram-inbox' / (hashlib.sha256(b'event1').hexdigest() + '.json')
    bridge.save(path, request)
    with patch.object(bridge.health, 'send_telegram', return_value={'ok': True}) as send:
        assert bridge.send_request('event1', 'I verified the repair.', tmp_path) == {'ok': True}
    send.assert_called_once_with('I verified the repair.', chat_id=42, bot='test-bot')


def test_failure_interruption_and_legacy_captured_answers_are_silent(tmp_path):
    for status in ('pending', 'running', 'answered'):
        request = {**bridge.addressed_message(payload(), source()), 'id': status, 'status': status,
                   'answer': 'Maintenance hook text must never be delivered.'}
        path = tmp_path / 'telegram-inbox' / (status + '.json')
        bridge.save(path, request)
    with patch.object(bridge, 'chat_once', return_value=1), \
         patch.object(bridge.health, 'send_telegram') as send:
        bridge.drain(tmp_path)
        bridge.drain(tmp_path)
    send.assert_not_called()
    for path in (tmp_path / 'telegram-inbox').glob('*.json'):
        record = json.loads(path.read_text())
        assert record['status'] in ('failed', 'interrupted')
        assert 'answer' not in record
