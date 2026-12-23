import io
import json
import os
from pathlib import Path
import tempfile
import threading
from datetime import datetime
import unittest
from unittest.mock import patch
from cointos import codex_inbox, interactive_mcp, mcp


class CodexInboxTests(unittest.TestCase):
    def event(self, seq=1):
        return dict(id=f'evt_{seq}', seq=seq, stream='agent.messages', type='message.sent',
                    publisher='worker', at=1, payload=dict(text='Result ready', to='codex_thread'))

    def test_replayed_event_is_not_redelivered_after_hook_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            codex_inbox.publish(root, 'thread', self.event())
            source = next((root/'thread/new').iterdir())
            source.rename(root/'thread/cur'/source.name)
            codex_inbox.publish(root, 'thread', self.event())
            self.assertEqual(list((root/'thread/new').iterdir()), [])
            message = json.loads(next((root/'thread/cur').iterdir()).read_text())
            self.assertEqual(message['text'], f'[#1 {datetime.fromtimestamp(1).astimezone().isoformat()} agent.messages message.sent @worker] Result ready')

    def test_event_text_omits_repeated_boilerplate_footer(self):
        rendered = codex_inbox.event_text(self.event())
        self.assertEqual(rendered, f'[#1 {datetime.fromtimestamp(1).astimezone().isoformat()} agent.messages message.sent @worker] Result ready')
        self.assertNotIn('external event observation', rendered)
        self.assertNotIn('send_message', rendered)
        self.assertNotIn('ephemeral_status', rendered)
        other = codex_inbox.event_text(dict(
            id='evt_2', seq=2, stream='agent.lifecycle.job', type='ephemeral.complete',
            payload={'job': 'j1', 'state': 'complete'},
        ))
        self.assertEqual(other, '[#2 time-unknown Job completed @cointos] Job j1')

    def test_idle_observation_cannot_block_or_duplicate_speech(self):
        stop = threading.Event()
        obs = dict(id='evt_1', seq=1, stream='agent.lifecycle.job', type='ephemeral.complete',
                   publisher='runtime', at=1, payload=dict(job='j1', state='complete'))
        speech = dict(self.event(2), publisher='system', type='words',
                      stream=codex_inbox.voice_stream('codex_thread', True),
                      payload={'recording': 'fixture', 'text': 'hello'})
        self.assertTrue(codex_inbox.addressed_voice('thread', speech))
        self.assertFalse(codex_inbox.addressed_voice('sibling', speech))
        self.assertFalse(codex_inbox.addressed_voice('thread', dict(speech, publisher='worker')))
        self.assertFalse(codex_inbox.addressed_voice('thread', dict(self.event(), brief='User (via voice transcription):')))
        frames = b''.join(('data: '+json.dumps(e)+'\n\n').encode()
                          for e in (obs, speech, self.event(3)))
        delivered = []

        def deliver(thread, event):
            if not delivered and event['seq'] == 1:
                raise codex_inbox.NoActiveTurn()
            delivered.append(event['seq'])
            if len(delivered) == 3:
                stop.set()
            return {'eventId': event['id']}

        with tempfile.TemporaryDirectory() as tmp, patch.object(
                codex_inbox.urllib.request, 'urlopen', side_effect=[io.BytesIO(frames), io.BytesIO(frames)]), \
                patch.object(codex_inbox, 'deliver', side_effect=deliver):
            codex_inbox.follow('http://fixture', 'token', 'codex_thread', 'thread', stop, root=tmp)
            self.assertEqual(delivered, [2, 1, 3])
            cursor = Path(tmp)/'thread/cointos-relay/codex_thread.json'
            self.assertEqual(json.loads(cursor.read_text()), {'after': 3})

    def test_addressed_message_wakes_idle_and_does_not_wake_sibling(self):
        msg = self.event(2)
        self.assertTrue(codex_inbox.addressed_message('thread', msg))
        self.assertFalse(codex_inbox.addressed_message('sibling', msg))
        self.assertFalse(codex_inbox.addressed_message('thread', dict(msg, stream='other.stream')))
        stop = threading.Event()
        obs = dict(id='evt_1', seq=1, stream='agent.lifecycle.job', type='ephemeral.complete',
                   publisher='runtime', at=1, payload=dict(job='j1', state='complete'))
        frames = b''.join(('data: '+json.dumps(e)+'\n\n').encode() for e in (obs, msg, self.event(3)))
        delivered = []

        def deliver(thread, event):
            if not delivered and event['seq'] == 1:
                raise codex_inbox.NoActiveTurn()
            delivered.append(event['seq'])
            if len(delivered) == 3:
                stop.set()
            return {'mode': 'start' if event['seq'] == 2 else 'steer', 'eventId': event['id']}

        with tempfile.TemporaryDirectory() as tmp, patch.object(
                codex_inbox.urllib.request, 'urlopen', side_effect=[io.BytesIO(frames), io.BytesIO(frames)]), \
                patch.object(codex_inbox, 'deliver', side_effect=deliver):
            codex_inbox.follow('http://fixture', 'token', 'codex_thread', 'thread', stop, root=tmp)
            self.assertEqual(delivered, [2, 1, 3])
            cursor = Path(tmp)/'thread/cointos-relay/codex_thread.json'
            self.assertEqual(json.loads(cursor.read_text()), {'after': 3})

    def test_stream_steers_then_commits_cursor(self):
        stop = threading.Event()
        stream = io.BytesIO(('data: '+json.dumps(self.event())+'\n\n').encode())
        with tempfile.TemporaryDirectory() as tmp, patch.object(codex_inbox.urllib.request, 'urlopen', return_value=stream):
            def deliver(thread, event):
                stop.set()
                return {'mode': 'steer', 'eventId': event['id'], 'turnId': 'turn'}
            with patch.object(codex_inbox, 'deliver', side_effect=deliver):
                codex_inbox.follow('http://fixture', 'generated', 'codex_thread', 'thread', stop, root=tmp)
            self.assertEqual(json.loads((Path(tmp)/'thread/cointos-relay/codex_thread.json').read_text())['after'], 1)

    def test_failed_steering_retains_event_without_queue_or_mailbox_fallback(self):
        stop = threading.Event()
        stream = io.BytesIO(('data: '+json.dumps(self.event())+'\n\n').encode())
        def fail(*args):
            stop.set()
            raise codex_inbox.SteeringUnavailable('fixture')
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(codex_inbox.urllib.request, 'urlopen', return_value=stream), \
             patch.object(codex_inbox, 'deliver', side_effect=fail), \
             patch.object(codex_inbox, 'publish') as legacy:
            codex_inbox.follow('http://fixture', 'generated', 'codex_thread', 'thread', stop, root=tmp)
            state = Path(tmp)/'thread/cointos-relay'
            self.assertFalse((state/'codex_thread.json').exists())
            self.assertEqual(json.loads((state/'codex_thread.delivery.json').read_text())['state'], 'retrying')
            legacy.assert_not_called()

    def test_thread_metadata_binds_separate_tokens_and_relays(self):
        def register(profile, *, client, session_id):
            return dict(id='codex_'+session_id, token='token-'+session_id), '', ''
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(interactive_mcp, 'register_session', side_effect=register), \
             patch.object(interactive_mcp.threading, 'Thread') as thread, \
             patch.object(interactive_mcp, 'call'):
            bindings = interactive_mcp.CodexBindings('fixture', 'http://fixture', 'generated-admin')
            tokens = [bindings.bind(dict(method='tools/call', params=dict(_meta=dict(threadId=t)))) for t in ['a', 'b', 'a']]
            self.assertEqual(tokens, ['token-a', 'token-b', 'token-a'])
            self.assertEqual(thread.call_count, 2)
            self.assertIsNone(bindings.bind(dict(method='tools/call', params={})))
            bindings.close()

    def test_request_scoped_token_is_used_without_global_identity(self):
        with patch.dict(os.environ, {'COINTOS_URL': 'http://fixture'}, clear=True), patch.object(mcp, 'call', return_value={}) as call:
            mcp.respond(dict(method='tools/call', params=dict(name='inbox', arguments={})), token='thread-specific')
            self.assertEqual(call.call_args.args[1], 'thread-specific')
            self.assertIn('capabilities', mcp.respond(dict(method='initialize')))
