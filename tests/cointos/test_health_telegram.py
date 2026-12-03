import io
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


def test_old_report_starts_neon_with_quote_and_returns_text(tmp_path):
    request = {**bridge.addressed_message(payload(), source()), 'id': 'event1'}
    output = '\n'.join(json.dumps({'type': 'text', 'sessionID': 'ses_reply', 'part': {'text': text}})
                       for text in ('I verified the repair.', 'No leaf-worthy knowledge changed.')) + '\n'
    process = type('Process', (), {'stdout': io.StringIO(output), 'wait': lambda self: 0})()
    with patch.object(bridge.subprocess, 'Popen', return_value=process) as launch, \
         patch.object(bridge.health, 'DEFAULT_DIAG_MODEL', 'opencode/gemini-4-neon'):
        answer = bridge.chat_once(request, tmp_path)
    command = launch.call_args.args[0]
    assert 'opencode/gemini-4-neon' in command
    assert '--session' not in command
    assert 'Prevention remains unresolved' in command[-1]
    assert 'please resolve prevention' in command[-1]
    assert answer.startswith('I verified the repair.')
    assert 'No leaf-worthy knowledge changed.' in answer
    assert bridge.health.diagnostic_sessions(tmp_path)[0]['session_id'] == 'ses_reply'


def test_drain_delivers_to_origin_chat_and_never_reexecutes_done(tmp_path):
    request = {**bridge.addressed_message(payload(), source()), 'id': 'event1', 'status': 'pending'}
    bridge.save(tmp_path / 'telegram-inbox' / 'request.json', request)
    with patch.object(bridge, 'chat_once', return_value='Verified the fix.') as run, \
         patch.object(bridge.health, 'send_telegram', return_value={'ok': True}) as send:
        bridge.drain(tmp_path)
        bridge.drain(tmp_path)
    run.assert_called_once()
    assert send.call_count == 2
    assert send.call_args.kwargs == {'chat_id': 42, 'bot': 'test-bot'}
    assert json.loads((tmp_path / 'telegram-inbox' / 'request.json').read_text())['status'] == 'done'
