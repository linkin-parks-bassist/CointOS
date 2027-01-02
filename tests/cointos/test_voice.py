import time
import asyncio
import json
import os
from http.client import IncompleteRead
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from cointos import chat, context, external_sessions, lifecycle, reply_tracking, service, storage, voice


class VoiceRoute(unittest.IsolatedAsyncioTestCase):
    def test_gofer_focus_with_opencode_and_tmux(self):
        from cointos import voice_focus
        pid = os.getpid()
        gofer = 'cointos-harness_gofer'
        sessions = [
            {'client': 'opencode', 'pid': 10, 'id': 'opencode_ses_active'},
            {'client': 'opencode', 'pid': 10, 'id': 'opencode_ses_old'},
            {'client': 'cointos-harness', 'pid': pid, 'id': gofer},
            {'client': 'cointos-harness', 'pid': -1, 'id': 'cointos-harness_dead'},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'active_opencode_10.json').write_text('{"id":"opencode_ses_active"}')
            rows = list(voice.candidates(sessions, [], root))
        self.assertEqual(rows, [(10, 'opencode_ses_active', True), (pid, gofer, True)])
        with patch.object(voice_focus, 'foreground_tty', return_value='/dev/pts/7'), \
             patch.object(voice_focus.subprocess, 'run') as clients:
            clients.return_value.stdout = '/dev/pts/8 51\n/dev/pts/7 52\n'
            self.assertEqual(list(voice_focus.display_rows(rows)), [rows[0], (52, gofer, True)])
            clients.return_value.stdout = ''
            self.assertEqual(list(voice_focus.display_rows(rows)), rows)

    async def test_external_session_replies_in_own_dashboard_thread(self):
        with tempfile.TemporaryDirectory() as directory:
            root = storage.initialize(Path(directory) / 'state')
            svc = dict(root=root, config={})
            with storage.transaction(root) as db:
                storage.put(db, 'streams', 'agent.messages', dict(id='agent.messages', recipient_field='payload.to'))
                for ident in ('codex_first', 'codex_second'):
                    storage.put(db, 'ephemera', ident, dict(id=ident, parent='__interactive__', driver='external', state='active'))
            actor = dict(external=True, identity='__interactive__', ephemeral=True, execution='codex_first')
            event = service.publish(svc, dict(stream='agent.messages', type='message.sent',
                                    payload=dict(to='codex_first', text='corner')), chat.ADDRESS)
            reply = dict(to=chat.ADDRESS, text='Understood', reply_to=event['id'])
            with self.assertRaisesRegex(ValueError, 'not in this conversation'):
                await service.tool(svc, dict(actor, execution='codex_second'), 'send_message', reply)
            sent = await service.tool(svc, actor, 'send_message', reply)
            message = chat.history(root, 'codex_first', 0, user_only=True)[-1]
            self.assertEqual(message['id'], sent['id'])
            self.assertEqual(message['publisher'], 'codex_first')
            self.assertEqual(message['reply_preview']['snippet'], 'corner')

    async def test_pinned_session_and_dedicated_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = storage.initialize(Path(directory) / 'state')
            token = Path(directory) / 'scheduler'
            token.write_text('fixture')
            app = service.application(root, {'scheduler_url':'http://127.0.0.1:1',
                'scheduler_token_file':str(token), 'poll_seconds':999}, 'http://127.0.0.1:4222')
            svc = app['service']
            for name in ('first', 'second'):
                external_sessions.register(svc, {'id': name, 'client':'codex', 'directory':directory,
                    'locality':'hosted', 'pid':123}, lambda *_:'fixture')
            with storage.transaction(root) as db:
                storage.put(db,'identities','agent',{'id':'agent','state':'paused'})
            async with TestClient(TestServer(app)) as client:
                endpoint = (str(client.make_url('/')).rstrip('/'), svc['token'])
                async def api(path):
                    return await asyncio.to_thread(voice.call, *endpoint, path)
                feed = await client.get('/external_sessions/codex_first/inbox?follow=1&brief=1',
                    headers={'Authorization':'Bearer ' + svc['token']})
                await asyncio.wait_for(feed.content.readuntil(b'\n\n'), 2)
                with patch.object(voice, '_events_endpoint', return_value=endpoint), \
                     patch.object(voice, 'focused', return_value=('codex_first', True)) as focus:
                    output = await asyncio.to_thread(voice.Voice, 'focused')
                    changed = await client.patch('/streams/' + output.stream, json={'preempt': False},
                                                 headers={'Authorization':'Bearer ' + svc['token']})
                    self.assertEqual(changed.status, 200)
                    await asyncio.to_thread(voice.Voice, 'focused')
                    self.assertFalse(next(s for s in await api('streams') if s['id'] == output.stream)['preempt'])
                    sessions = await api('external_sessions')
                    self.assertEqual(output.label, next(row['name'] for row in sessions if row['id'] == 'codex_first'))
                    focus.return_value = ('codex_second', True)
                    for text in ('turn', ' left at the next'):
                        await asyncio.to_thread(output.type, text)
                    # Lose the first acknowledgement after the service commits.
                    receipts = []
                    def interrupted(path, body):
                        event = voice.call(*endpoint, path, body)
                        receipts.append(event['id'])
                        if len(receipts) == 1:
                            raise IncompleteRead(b'{', 12)
                        return event
                    with patch.object(output, 'api', side_effect=interrupted), patch.object(voice, 'time', monotonic=time.monotonic):
                        await asyncio.to_thread(output.flush)
                    self.assertEqual(len(receipts), 2)
                    self.assertEqual(receipts[0], receipts[1])
                    self.assertFalse(output.outbox)
                    await asyncio.to_thread(output.type, 'corner')
                    await asyncio.to_thread(output.flush)
                    async def first_batch():
                        while True:
                            frame = await feed.content.readuntil(b'\n\n')
                            if b'data: ' in frame:
                                return frame
                    async def read_brief():
                        frame = await asyncio.wait_for(first_batch(), 2)
                        ev = json.loads(frame.split(b'data: ', 1)[1])
                        self.assertNotIn('preempt', ev)
                        return ev['brief']
                    first, second = await read_brief(), await read_brief()
                    self.assertIn('] User (via voice transcription):', first)
                    self.assertIn(receipts[0], first)
                    self.assertTrue(first.endswith('turn left at the next'))
                    self.assertNotIn('User (via voice transcription)', second)
                    self.assertTrue(second.endswith('corner'))
                    feed.close()
                    dedicated = await asyncio.to_thread(voice.Voice, 'agent')
                    self.assertEqual(focus.call_count, 2)
                    self.assertEqual(await api('external_sessions/codex_second/inbox'), [])
                    events = await api('external_sessions/codex_first/inbox')
                    self.assertEqual([e['payload']['text'] for e in events], ['turn left at the next','corner'])
                    self.assertIn(events[1]['id'], second)
                    self.assertEqual({e['type'] for e in events}, {'message.sent'})
                    self.assertEqual([m['id'] for m in chat.history(root, 'codex_first', 0, user_only=True)],
                                     [e['id'] for e in events])
                    from cointos.codex_inbox import addressed_voice
                    self.assertTrue(all(addressed_voice('first', e) for e in events))
                    self.assertEqual(len({e['payload']['recording'] for e in events}), 1)
                    actor = {'external': True, 'identity': '__interactive__', 'ephemeral': True, 'execution': 'codex_first'}
                    ref = {'id': events[0]['seq']}
                    self.assertEqual(await service.tool(svc, actor, 'read_event', ref), events[0])
                    with self.assertRaises(ValueError):
                        await service.tool(svc, dict(actor, execution='codex_second'), 'read_event', ref)
                    self.assertNotEqual(output.stream, dedicated.stream)
                    self.assertEqual((await asyncio.to_thread(voice.Voice, 'agent')).stream, dedicated.stream)


    async def test_retry_across_upgrade_and_job_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = storage.initialize(Path(directory) / 'state')
            svc = dict(root=root, config={})
            stream = voice.voice_stream('job:first', True)
            with storage.transaction(root) as db:
                storage.put(db, 'streams', stream, dict(id=stream))
                storage.put(db, 'streams', 'agent.messages', dict(id='agent.messages', recipient_field='payload.to'))
                for ident in ('first', 'second'):
                    job = dict(id=ident, parent='agent', origin='first', state='running')
                    storage.put(db, 'ephemera', ident, job)
                    lifecycle.ensure_job_message_inbox(db, job)
                storage.put(db, 'subscriptions', stream, dict(id=stream, stream=stream, target='agent', execution='first'))
            body = dict(id='speech_old', type='words', stream=stream, payload=dict(text='one', recording='take'))
            old = service.publish(svc, body)
            self.assertEqual(await service._desktop_speech(svc, body), old)
            with storage.transaction(root) as db:
                self.assertEqual(storage.events(db, 'agent.messages'), [])
                lifecycle.bind_job_successor(db, 'first', 'second')
            body = dict(body, id='speech_new')
            one, two = await asyncio.gather(*(service._desktop_speech(svc, body) for _ in range(2)))
            self.assertEqual(one, two)
            self.assertEqual(one['payload']['to'], 'second')
            with self.assertRaisesRegex(ValueError, 'different content'):
                await service._desktop_speech(svc, dict(body, payload=dict(body['payload'], recording='other')))
            self.assertEqual([m['id'] for m in chat.history(root, 'first', 0, user_only=True)], [one['id']])

    async def test_shared_hub_history_and_tracking(self):
        with tempfile.TemporaryDirectory() as directory:
            root = storage.initialize(Path(directory) / 'state')
            token = Path(directory) / 'scheduler'
            token.write_text('fixture')
            app = service.application(root, {'scheduler_url':'http://127.0.0.1:1',
                'scheduler_token_file':str(token), 'poll_seconds':999}, 'http://127.0.0.1:4222')
            svc = app['service']
            with storage.transaction(root) as db:
                storage.put(db,'identities','agent',{'id':'agent','state':'paused'})
                storage.put(db, 'subscriptions', 'messages.agent', dict(id='messages.agent',
                    stream='agent.messages', target='agent', equals={'payload.to': 'agent'}))
            async with TestClient(TestServer(app)) as client:
                endpoint = (str(client.make_url('/')).rstrip('/'), svc['token'])
                with patch.object(voice, '_events_endpoint', return_value=endpoint):
                    dedicated = await asyncio.to_thread(voice.Voice, 'agent')
                    frames = chat.frames(svc, service._router(svc), 'agent', include_roster=False, user_only=True)
                    self.assertEqual(json.loads((await anext(frames))[6:])['messages'], [])
                    dedicated.type('direct')
                    await asyncio.to_thread(dedicated.flush)
                    dedicated.type('next')
                    await asyncio.to_thread(dedicated.finish)
                    update = json.loads((await asyncio.wait_for(anext(frames), 2))[6:])
                    await frames.aclose()
                    self.assertFalse(update['reset'])
                    self.assertEqual([m['text'] for m in update['messages'] if m['mine'] and m['dictated']],
                                     ['direct', 'next'])
                    with storage.transaction(root) as db:
                        self.assertEqual(storage.events(db, dedicated.stream), [])
                        direct = [e for e in storage.events(db, 'agent.messages') if e['payload']['to'] == 'agent']
                        ids = [e['id'] for e in direct]
                        self.assertEqual(len(ids), 2)
                        self.assertEqual(reply_tracking.unhandled_message_ids(db, 'agent'), ids)
                        burst = context.Burst()
                        for i, event in enumerate(direct):
                            self.assertEqual(event['publisher'], chat.ADDRESS)
                            self.assertEqual(event['payload'], dict(to='agent', text=['direct','next'][i],
                                recording=dedicated.recording, dictated=True, reply_via=chat.ADDRESS))
                            self.assertEqual(db.execute('SELECT count(*) FROM deliveries WHERE event=?',
                                (event['id'],)).fetchone()[0], 1)
                            brief = context.brief(event, None, limit=1, flags={'handled':False}, burst=burst)
                            self.assertEqual('via voice transcription' in brief, i == 0)
                            self.assertIn(ids[i], brief)
                        new = dict(event, payload=dict(event['payload'], recording='other'))
                        self.assertIn('via voice transcription', context.brief(new, None, burst=burst))
                        storage.put(db, 'identities', 'agent', dict(id='agent', state='active'))
                    reminder, = reply_tracking.check_unhandled(svc, service.publish, now=time.time()+181)
                    self.assertEqual([m['event_id'] for m in reminder['payload']['unhandled']], ids)
                    with storage.transaction(root) as db:
                        storage.put(db, 'identities', 'agent', dict(id='agent', state='paused'))
                        reply_tracking.mark_handled(db, 'agent', ids)
                        self.assertEqual(reply_tracking.unhandled_message_ids(db, 'agent'), [])
                    mobile = await service._hub_send(svc, chat.ADDRESS, dict(to='agent', text='phone', dictated=True))
                    typed = await service._hub_send(svc, chat.ADDRESS, dict(to='agent', text='typed'))
                    self.assertIn('via voice transcription', context.brief(mobile, None))
                    self.assertNotIn('via voice transcription', context.brief(typed, None))
                    history = chat.history(root, 'agent', 0, user_only=True)
                    self.assertEqual([m['id'] for m in history], ids + [mobile['id'], typed['id']])
                    self.assertEqual([m.get('dictated',False) for m in history], [True, True, True, False])
                    self.assertEqual([m['handled'] for m in history], [True, True, False, False])
                    self.assertTrue(all(m['mine'] for m in history))

    async def test_job_viewer_routes_to_current_execution_only(self):
        import hashlib
        import os
        from cointos.viewer_window import _start
        with tempfile.TemporaryDirectory() as directory:
            root = storage.initialize(Path(directory) / 'state')
            token = Path(directory) / 'scheduler'
            token.write_text('fixture')
            app = service.application(root, {'scheduler_url':'http://127.0.0.1:1',
                'scheduler_token_file':str(token), 'poll_seconds':999}, 'http://127.0.0.1:4222')
            received = asyncio.Queue()

            async def runtime_fixture(svc, action, body=None):
                if action.endswith('/inputs'):
                    received.put_nowait((action, body))
                    return {}
                return dict(revision=1, phase='running', requests=[], instance={'id':'child'})

            self.enterContext(patch.object(service, 'runtime', runtime_fixture))
            job = dict(created_at=time.time(), id='child', origin='original', parent='agent', state='running', name='Scout')
            with storage.transaction(root) as db:
                storage.put(db, 'identities', 'agent', {'id':'agent','state':'paused','instance':'parent'})
                storage.put(db, 'ephemera', 'child', job)
                lifecycle.ensure_job_message_inbox(db, job)
            folder = root / 'ephemera' / 'original'
            folder.mkdir(parents=True)
            (folder / 'agent.json').write_text('{}')
            self.enterContext(patch.object(service.knowledge, 'startup', return_value='fixture'))
            viewers = root / 'viewers'
            viewers.mkdir(exist_ok=True)
            path = viewers / (hashlib.sha256(b'original').hexdigest() + '.json')
            pid = os.getpid()
            record = dict(pid=pid, start=_start(pid), kind='tui')
            jobs = [dict(job, id='original', successor='child'), job, dict(job, id='old', state='stopped')]
            for change in [dict(start='stale'), dict(kind='monitor'), {}]:
                path.write_text(json.dumps({**record, **change}))
                rows = list(voice.candidates([], [], root, jobs=jobs))
                self.assertEqual(rows, [] if change else [(pid, 'job:child', True)])
            async with TestClient(TestServer(app)) as client:
                endpoint = (str(client.make_url('/')).rstrip('/'), app['service']['token'])
                with patch.object(voice, '_events_endpoint', return_value=endpoint), patch.object(
                        voice, 'focused', return_value=rows[0][1:]):
                    output = await asyncio.to_thread(voice.Voice, 'focused')
                    self.assertEqual(output.label, 'Scout')
                    output.type('fixture words')
                    await asyncio.to_thread(output.flush)
                    action, delivery = await asyncio.wait_for(received.get(), 2)
                    self.assertEqual(action, 'instances/child/inputs')
                    self.assertIn('fixture words', delivery['text'])
                    self.assertIn('User (via voice transcription)', delivery['text'])
                    with storage.transaction(root) as db:
                        event, = storage.events(db, 'agent.messages')
                        self.assertEqual(event['payload']['to'], 'child')
                        self.assertEqual(storage.events(db, output.stream), [])
                        self.assertEqual(reply_tracking.unhandled_message_ids(db, 'agent'), [])
                        self.assertEqual([r[0] for r in db.execute(
                            'SELECT subscription FROM deliveries WHERE event=?', (event['id'],))], ['messages.child'])


class TerminalLookup(unittest.TestCase):
    def test_title_probe_refreshes_cache_and_retries_overwritten_marker(self):
        from unittest.mock import Mock
        from cointos import voice_focus
        frame = Mock()
        frame.get_name.side_effect = ['busy', 'voice-marker']
        with patch('os.listdir', return_value=[]), \
             patch.object(voice_focus, 'foreground_tty', return_value='/dev/pts/6'), \
             patch.object(voice_focus.secrets, 'token_hex', return_value='marker'), \
             patch.object(voice_focus.time, 'monotonic', side_effect=[0, 0, .01, .2, .2, .21]), \
             patch.object(voice_focus.time, 'sleep'), patch('os.open', return_value=5), \
             patch('os.close'), patch('os.write') as write:
            self.assertEqual(voice_focus.resolve([(10, 'agent', False)], frame), ('agent', False))
        self.assertEqual(frame.clear_cache.call_count, 2)
        self.assertEqual(write.call_count, 3)

    def test_detached_opencode_uses_only_foreground_opencode_parent(self):
        import io
        import os
        from types import SimpleNamespace
        from cointos import voice_focus

        device = os.makedev(136, 6)
        rows = {10: '10 (opencode) S 9 10 10 0 -1',
                9: f'9 (opencode) S 8 9 8 {device} 9'}

        def proc_stat(path):
            return io.StringIO(rows[int(path.split('/')[2])])

        with (patch('builtins.open', side_effect=proc_stat),
              patch.object(os, 'readlink', return_value='/bin/opencode'),
              patch.object(os.path, 'samefile', return_value=True) as same,
              patch.object(os, 'stat', return_value=SimpleNamespace(st_rdev=device))):
            self.assertEqual(voice_focus.foreground_tty(10), '/dev/pts/6')
            same.assert_called_once_with('/proc/10/exe', '/proc/9/exe')
            same.return_value = False
            self.assertIsNone(voice_focus.foreground_tty(10))
            same.return_value = True
            rows[9] = f'9 (opencode) S 8 9 8 {device} 77'
            self.assertIsNone(voice_focus.foreground_tty(10))


class CodexVoice(unittest.IsolatedAsyncioTestCase):
    async def test_short_title_needs_unique_loaded_thread_across_pages(self):
        from unittest.mock import AsyncMock
        from cointos.voice_codex import resolve
        control = AsyncMock()
        thread = '01900000-1111-7000-8000-000000000001'
        control.rpc.side_effect = [{'data': [thread], 'nextCursor':'more'},
                                   {'data': [thread[:-1] + '2']}]
        with self.assertRaises(ValueError):
            await resolve(control, thread[:-6])
        control.rpc.side_effect = [{'data': [thread]}, {'thread':{'cwd':'/fixture'}}]
        self.assertEqual(await resolve(control, thread[:-6]), (thread, '/fixture'))
        control.rpc.assert_called_with('thread/read', {'threadId':thread, 'includeTurns':False})

    async def test_old_codex_title_matches_only_one_exact_loaded_name(self):
        from unittest.mock import AsyncMock
        from cointos.voice_focus import thread_prefix
        from cointos.voice_codex import resolve
        prefix = thread_prefix('⠋ Inspect events | project')
        self.assertEqual(prefix, thread_prefix('Inspect events | project'))
        for status in ('? ', '❓ ', 'Waiting for input | ', '⚠ Waiting for approval: '):
            self.assertEqual(prefix, thread_prefix(status + 'Inspect events | project'))
        self.assertNotIn('Inspect', prefix)
        self.assertFalse(thread_prefix('Inspect... | project'))
        control = AsyncMock()
        page = {'data': ['one', 'two']}
        hit = {'thread': {'name': 'Inspect events', 'cwd': '/fixture'}}
        other = {'thread': {'name': 'Inspect', 'cwd': '/fixture'}}
        control.rpc.side_effect = [page, other, hit]
        self.assertEqual((await resolve(control, prefix))[1], '/fixture')
        for row in (hit, other):
            control.rpc.side_effect = [page, row, row]
            with self.assertRaises(ValueError):
                await resolve(control, prefix)

    def test_codex_name_cannot_override_thread_field(self):
        from cointos import voice_focus
        prefix = '01900000-1111-7000'
        other = '02900000-2222-7000-8000-000000000001'
        self.assertEqual(voice_focus.thread_prefix(f'⠋ {prefix}… | review {other}'), prefix)
        with patch('os.listdir', return_value=['123']), patch('os.readlink', return_value='/bin/codex'):
            rows = list(voice_focus.terminal_rows([(50, 'codex_old', True)], ''))
        self.assertEqual(rows, [(123, 'codex:123:', True)])

    def test_title_binds_terminal_before_first_mcp_call(self):
        from cointos import voice_focus
        from unittest.mock import Mock
        from types import SimpleNamespace
        import json
        thread = '01900000-1111-7000-8000-000000000001'
        with patch('os.listdir', return_value=['123']), patch('os.readlink', return_value='/bin/codex'):
            rows = list(voice_focus.terminal_rows([], 'Working | ' + thread[:-6] + '...'))
        self.assertEqual(rows, [(123, 'codex:123:' + thread[:-6], True)])
        api = Mock(return_value=[])
        result = SimpleNamespace(returncode=0, stdout=json.dumps([thread, '/fixture']))
        with patch.object(voice.subprocess, 'run', return_value=result), patch.object(voice.subprocess, 'Popen'):
            self.assertEqual(voice.bind_codex(api, 123, thread[:-6]), 'codex_' + thread)
        self.assertEqual(api.call_args.args[1]['id'], thread)


class VoiceBatch(unittest.TestCase):
    def test_truncated_final_ack_stops_after_three_attempts(self):
        with patch.object(voice.Voice, 'api', return_value=[{'id': 'agent'}]), \
                patch.object(voice, '_events_endpoint'), patch.object(voice.time, 'sleep'):
            output = voice.Voice('agent')
            output.type('last words')
            with patch.object(output, 'api', side_effect=IncompleteRead(b'')) as api:
                with self.assertRaises(IncompleteRead):
                    output.finish()
                self.assertEqual(api.call_count, 3)
                self.assertEqual(len(output.outbox), 1)

    def test_delivery_outage_preserves_order_id_and_unfinished_text(self):
        with patch.object(voice.Voice, 'api', return_value=[{'id': 'agent'}]), \
                patch.object(voice, '_events_endpoint'), patch.object(voice.time, 'sleep'):
            output = voice.Voice('agent')
            with patch.object(output, 'api', side_effect=[TimeoutError(), OSError(), ValueError(), {}, {}]) as api:
                output.type('First.')
                output.phrase_end()
                output.type('Still speaking')
                output.retry_at = 0
                output.flush_retry()
                self.assertEqual(output.pending, ['Still', 'speaking'])
                output.finish()
                events = [call.args[1] for call in api.call_args_list]
                self.assertEqual(len({e['id'] for e in events[:4]}), 1)
                self.assertEqual([e['payload']['text'] for e in events[3:]], ['First.', 'Still speaking'])

    def test_pause_stop_and_uninterrupted_speech(self):
        sent = []
        def api(path, body=None):
            if path == 'identities':
                return [{'id':'agent'}]
            if path == 'events':
                sent.append(body['payload']['text'])

        with patch.object(voice.Voice, 'api', side_effect=api), patch.object(voice, '_events_endpoint'), \
                patch.object(voice.time, 'monotonic') as clock:
            output = voice.Voice('agent')
            clock.return_value = 0
            output.type('one two three four five')
            clock.return_value = 6
            output.type('six seven')
            self.assertEqual(sent, [])
            output.phrase_end()
            self.assertEqual(sent, [])
            output.type('yes.')
            output.phrase_end()
            output.phrase_end()
            self.assertEqual(sent, ['one two three four five six seven yes.'])
            output.type('ongoing')
            clock.return_value = 20.99
            output.type('speech')
            self.assertEqual(len(sent), 1)
            clock.return_value = 21
            self.assertEqual(len(sent), 1)
            output.phrase_end()
            self.assertEqual(len(sent), 1)
            words = [str(i) for i in range(83)]
            output.type(' '.join(words))
            self.assertEqual(sent[1:], [])
            output.finish()
            output.finish()
            self.assertEqual(sent[1:], ['ongoing speech ' + ' '.join(words)])

    def test_sentence_endings_inside_one_commit_and_across_commits(self):
        sent = []
        def api(path, body=None):
            if path == 'identities':
                return [{'id':'agent'}]
            if path == 'events':
                sent.append(body['payload']['text'])

        with patch.object(voice.Voice, 'api', side_effect=api), patch.object(voice, '_events_endpoint'):
            output = voice.Voice('agent')
            updates = []
            output.indicator = lambda state, label: updates.append((state, label))
            output.progress()
            self.assertEqual(updates[-1], ('live', 'agent'))
            output.type('Ask Dr. Jones, about version 3.1')
            self.assertEqual(updates[-1], ('live', 'agent'))
            self.assertEqual(sent, [])
            output.type('today. “Really?” Yes! Then... maybe')
            self.assertEqual(sent, [])
            output.phrase_end()
            self.assertEqual(sent, [])
            output.type('“Tomorrow?”')
            output.progress('“Tomorrow?”')
            output.phrase_end()
            self.assertEqual(sent, ['Ask Dr. Jones, about version 3.1 today. “Really?” Yes! Then... maybe “Tomorrow?”'])
            self.assertEqual(updates[-1], ('live', 'agent'))
            self.assertEqual(output.pending, [])

    def test_drafts_never_publish(self):
        batches = []
        def api(path, body=None):
            if path == 'identities':
                return [{'id':'agent'}]
            if path == 'events':
                batches.append(body['payload']['text'])
        with patch.object(voice.Voice, 'api', side_effect=api), patch.object(voice, '_events_endpoint'):
            output = voice.Voice('agent')
            output.progress('Yes. ' * 50)
            output.finish()
            self.assertEqual(batches, [])

    def test_focus_pinned_once_and_resolved_per_session(self):
        # The dictation target is resolved once when a session starts and stays
        # pinned for every utterance, even while the focused window moves.
        published = []
        def api(path, body=None):
            if path == 'events':
                published.append(body)
                return body
            return {}

        with patch.object(voice, '_events_endpoint', return_value=('http://x/', 'token')), \
             patch.object(voice, 'focused', return_value=('first', True)) as focus, \
             patch.object(voice.Voice, 'api', side_effect=api):
            output = voice.Voice('focused')
            pinned_stream = output.stream
            self.assertEqual(output.target, 'first')
            self.assertEqual(focus.call_count, 1)

            # Focus moves to another window mid-session: the pinned target holds.
            focus.return_value = ('second', True)
            output.type('still on the first window.')
            output.flush()
            self.assertEqual(published[-1]['stream'], pinned_stream)
            self.assertEqual(pinned_stream, voice.voice_stream('first', True))
            self.assertEqual(focus.call_count, 1)

            # A new dictation session resolves the newly focused window.
            other = voice.Voice('focused')
            self.assertEqual(other.target, 'second')
            self.assertEqual(focus.call_count, 2)
            self.assertNotEqual(other.stream, pinned_stream)


def test_mic_envelope_tracks_speech_without_changing_with_packet_size():
    from cointos.voice_indicator import Envelope

    env = Envelope()
    assert env.step(0, .016) == 0
    attack = env.step(.5, .016)
    assert 99 <= attack <= 100
    release = env.step(0, .016)
    assert 15 < attack - release < 20
    assert env.step(0, .6) == 0
    split = Envelope()
    split.step(.5, .008)
    assert split.step(.5, .008) == attack
