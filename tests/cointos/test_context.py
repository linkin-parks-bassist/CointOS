import json
from pathlib import Path
import tempfile
from datetime import datetime
import unittest
from cointos import context


class Windows(unittest.TestCase):
    def events(self,n):
        return [{'id':'evt_'+str(i),'seq':i,'at':i,'stream':'chat','type':'message.received',
            'publisher':'user','payload':{'text':'message '+str(i)}} for i in range(1,n+1)]

    def test_burst_resets_on_gap_different_event_recording_flags_and_reconnect(self):
        burst = context.Burst()
        def render(at, *, flags=None, recording='a', **changes):
            event = dict(self.events(1)[0], at=at, **changes)
            event['payload']['recording'] = recording
            return context.brief(event, None, burst=burst, burst_seconds=10, flags=flags)
        self.assertTrue(render(1).startswith('[#'))
        self.assertEqual(render(10.99), 'message 1')
        self.assertEqual(render(19), 'message 1')
        self.assertTrue(render(29).startswith('[#'))
        for changes in ({'stream':'other'}, {'type':'other'}, {'publisher':'other'}, {'recording':'b'}):
            self.assertTrue(render(30, **changes).startswith('[#'))
            self.assertTrue(render(31).startswith('[#'))
        self.assertIn('handled=false]', render(32, flags={'handled':False}))
        self.assertTrue(render(33).startswith('[#'))
        burst = context.Burst()
        self.assertTrue(render(34).startswith('[#'))

    def test_stream_burst_history_preserves_archives_and_default_headers(self):
        from cointos import storage
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp)/'state')
            folder = Path(tmp)/'agent'
            definition = {'id':'test','event_history':{'max_events':10,'trim_events':2,'include':[{'stream':'chat'}]}}
            events = self.events(3)
            for seconds in (None, 10, 0):
                if seconds is not None:
                    with storage.transaction(root) as db:
                        storage.put(db, 'streams', 'chat', {'id':'chat', 'burst_seconds':seconds})
                result = context.packet(folder, definition, events, events[-1], job_root=root)
                self.assertTrue(result['context']['history'][0]['content'].startswith('[#'))
                self.assertEqual(result['text'].startswith('[#'), not seconds)
                self.assertEqual(json.loads((folder/'events/evt_3.json').read_text()), events[-1])

    def test_batch_rotation_matches_coin_and_preserves_retained_prefix(self):
        config={'max_events':20,'trim_events':7,'include':[{'stream':'chat'}]}
        self.assertEqual(len(context.window(self.events(19),config)),19)
        self.assertEqual([v['seq'] for v in context.window(self.events(20),config)],list(range(8,21)))
        self.assertEqual([v['seq'] for v in context.window(self.events(26),config)],list(range(8,27)))
        self.assertEqual([v['seq'] for v in context.window(self.events(27),config)],list(range(15,28)))
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'test','context':'identity instructions','event_history':config}
            before=context.packet(directory,definition,self.events(18),self.events(18)[-1])
            after=context.packet(directory,definition,self.events(19),self.events(19)[-1])
            self.assertEqual(after['context']['history'][:17],before['context']['history'])
            self.assertEqual(after['context']['history'][17]['content'],before['text'])
            current=Path(directory)/'events/evt_19.json'
            self.assertEqual(json.loads(current.read_text())['payload']['text'],'message 19')
            self.assertTrue((Path(directory)/'agent.json').exists())
            self.assertIn('identity instructions',context.knowledge.read(directory,'local:where/am/i.md')['source'])
            self.assertFalse((Path(directory)/'identity.md').exists())
            # Explicit config changes are read from disk, not an obsolete database copy.
            path=Path(directory)/'agent.json';value=json.loads(path.read_text())
            value['event_history'].update(max_events=5,trim_events=2);path.write_text(json.dumps(value))
            context.packet(directory,definition,self.events(20),self.events(20)[-1])
            self.assertLessEqual(len(json.loads((Path(directory)/'context/window.json').read_text())['events']),5)

    def test_untruncated_single_wake_and_burst(self):
        from cointos import storage
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp)/'state')
            folder = Path(tmp)/'agent'
            definition = {'id':'test','event_history':{'max_events':10,'trim_events':2,
                          'max_event_chars':5,'include':[{'stream':'chat'}]}}
            events = self.events(2)
            text = 'long ' * 2000 + 'tail'
            for event in events:
                event['payload']['text'] = text
            with storage.transaction(root) as db:
                storage.put(db,'streams','chat',{'id':'chat','truncate':False,'burst_seconds':10})
            single = context.packet(folder, definition, events[:1], events[0], job_root=root)
            self.assertTrue(single['text'].endswith(text))
            follow = context.packet(folder, definition, events, events[-1], job_root=root)
            self.assertEqual(follow['text'], text)
            self.assertTrue(context.brief(events[0], None).endswith('...'))
            voice = dict(events[0], stream='voice.test', publisher='system', type='words')
            self.assertTrue(context.brief(voice, None).endswith(text))
            self.assertTrue(context.brief(voice, None, truncate=True).endswith('...'))

    def test_large_event_text_and_configurable_projection_limit(self):
        body='begin '+('event detail ' * 800)+' end'
        event=self.events(1)[0];event['payload']['text']=body
        default=context.brief(event,Path('/generated/event.json'))
        self.assertIn(body[:1000],default)
        self.assertNotIn('/generated/',default)
        self.assertLess(len(default),len(body))
        with tempfile.TemporaryDirectory() as directory:
            config={'max_events':5,'trim_events':2,'include':[{'stream':'chat'}],'max_event_chars':12000}
            packet=context.packet(directory,{'id':'long-event','event_history':config},[event],event)
            self.assertIn(' '.join(body.split()),packet['text'])
            self.assertEqual(json.loads((Path(directory)/'events/evt_1.json').read_text())['payload']['text'],body)
        for invalid in (0,-1,True,'8192'):
            with self.assertRaises(ValueError):context.policy({**config,'max_event_chars':invalid})

    def test_scoped_history_does_not_copy_other_streams(self):
        config={'max_events':5,'trim_events':2,'include':[{'stream':'chat','equals':{'publisher':'user'}}]}
        values=self.events(3);values[0]['publisher']='other';values[1]['stream']='private'
        self.assertEqual([v['seq'] for v in context.selected(values,config)],[3])

    def test_full_duplex_telegram_history_shares_batch_window(self):
        config={'max_events':20,'trim_events':7,'include':[
            {'stream':'telegram.a.inbox'}, {'stream':'telegram.a.receipts'}]}
        events=self.events(27)
        for event in events:
            sent=event['seq'] % 2 == 0
            event.update(stream='telegram.a.'+('receipts' if sent else 'inbox'),
                type='telegram.message.delivered' if sent else 'telegram.message')
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'duplex','event_history':config}
            first=context.packet(directory,definition,events,events[17])
            second=context.packet(directory,definition,events,events[18])
            self.assertEqual(second['context']['history'][:-1],first['context']['history'])
            self.assertEqual(second['context']['history'][-1]['content'],first['text'])
            context.packet(directory,definition,events,events[-1])
            selected=json.loads((Path(directory)/'context/window.json').read_text())['events']
            self.assertEqual(selected,['evt_'+str(i) for i in range(15,28)])
            self.assertTrue((Path(directory)/'events/evt_2.json').exists())

    def test_telegram_briefs_carry_telegrams_own_message_id(self):
        inbox={'id':'evt_tg','seq':1,'at':0,'stream':'telegram.a.inbox','type':'telegram.message','publisher':'source:a.telegram',
            'payload':{'route':'bound','message':{'message_id':142,'from':{'id':7},'text':'react to this'}}}
        self.assertIn('Telegram message received from 7 (telegram message_id 142): react to this',context.brief(inbox,Path('/e.json')))
        receipt={'id':'evt_rc','seq':2,'at':0,'stream':'telegram.a.receipts','type':'telegram.message.delivered','publisher':'a',
            'payload':{'method':'sendMessage','text':'my reply','receipt':{'ok':True,'result':{'message_id':143}}}}
        self.assertIn('Telegram delivery of sendMessage (telegram message_id 143): my reply',context.brief(receipt,Path('/r.json')))
        retried={'id':'evt_rc3','seq':5,'at':0,'stream':'telegram.a.receipts','type':'telegram.message.delivered','publisher':'a',
            'payload':{'method':'sendMessage','text':'my reply','attempts':3,'receipt':{'ok':True,'result':{'message_id':145}}}}
        self.assertIn('Telegram delivery of sendMessage (telegram message_id 145): my reply [attempt 3; earlier attempts may have been delivered too]',
                      context.brief(retried, Path('/r3.json')))
        long_receipt={'id':'evt_rc2','seq':4,'at':0,'stream':'telegram.a.receipts','type':'telegram.message.delivered','publisher':'a',
            'payload':{'method':'sendMessage','text':'One two three four five six seven eight nine ten','receipt':{'ok':True,'result':{'message_id':144}}}}
        long_brief = context.brief(long_receipt, Path('/r2.json'))
        self.assertIn('Telegram delivery of sendMessage (telegram message_id 144): One two three four five six...', long_brief)
        self.assertNotIn('seven eight', long_brief)
        bare={'id':'evt_bare','seq':3,'at':0,'stream':'telegram.a.inbox','type':'telegram.message','publisher':'source:a.telegram',
            'payload':{'route':'bound','message':{'from':None,'text':None}}}
        self.assertIn('[attachment]',context.brief(bare,Path('/b.json')))
        self.assertNotIn('message_id',context.brief(bare,Path('/b.json')))

    def test_telegram_reply_context_is_injected(self):
        event = self.events(1)[0]
        message = {'message_id': 142, 'from': {'id': 7}, 'text': 'Yes, do that'}
        event.update(type='telegram.message', payload={'message': message})
        for original, quote, expected in (
            ({'text': 'Run the checks?'}, None, ': Run the checks?'),
            ({'caption': 'Review this image?'}, None, ': Review this image?'),
            ({'text': 'Full message'}, {'text': 'Selected quote'}, ': Selected quote'),
            ({}, None, ''),
        ):
            with self.subTest(original=original, quote=quote), tempfile.TemporaryDirectory() as directory:
                message.update(reply_to_message={'message_id': 141, **original}, quote=quote)
                packet = context.packet(directory, {'id': 'agent'}, [event], event)
                self.assertIn(
                    'Yes, do that | Reply to Telegram message (telegram message_id 141)' + expected,
                    packet['text'],
                )

    def test_compact_brief(self):
        event = self.events(1)[0]
        rendered = context.brief(event, Path('/generated/event.json'))
        self.assertEqual(rendered, f'[#1 {datetime.fromtimestamp(1).astimezone().isoformat()} chat message.received @user] message 1')

    def test_changed_execution_binding_refuses_instead_of_ignoring_config(self):
        with tempfile.TemporaryDirectory() as directory:
            definition={'id':'agent','backend':'local','context':'identity'}
            context.register(directory,definition)
            path=Path(directory)/'agent.json';config=json.loads(path.read_text());config['backend']='hosted';path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError,'rebind'):
                context.packet(directory,definition,self.events(1),self.events(1)[0])


class HumanReadableEvents(unittest.TestCase):
    def test_job_report_displays_once_and_retains_raw_archive(self):
        from cointos import storage
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp))
            folder = root / 'agent'
            job = 'event_123456789abcdef'
            with storage.transaction(root) as db:
                storage.put(db, 'ephemera', job, {'id':job, 'name':'Iris', 'title':'Flight renderer'})
            text = 'Restored the navigation overlay.\n\nAll checks passed.'
            result = {'request':{'id':'private-request-id'}, 'output':{'text':text},
                      'status':{'instance':{'result':text}}, 'input_counts':{'failed':0}}
            event = dict(id='evt_42', seq=42, at=1795600000, stream='agent.jobs',
                         type='ephemeral.complete', publisher='runtime', payload={'job':job, 'result':result})
            rendered = context.packet(folder, {'id':'agent'}, [event], event, job_root=root)['text']
            self.assertIn('Job result @runtime]\nIris — Flight renderer\n\n' + text, rendered)
            self.assertEqual(rendered.count(text), 1)
            self.assertNotIn(job, rendered)
            self.assertNotIn('private-request-id', rendered)
            self.assertEqual(json.loads((folder/'events/evt_42.json').read_text()), event)

    def test_failure_and_nested_fields(self):
        event = dict(seq=9, stream='agent.lifecycle.j', type='ephemeral.failed', publisher='runtime',
                     payload={'job':'j', 'details':{'runtime_revision':88, 'reason':'No disk space'}})
        text = context.brief(event, None, job={'name':'Iris'})
        self.assertIn('Job failed @runtime]\nIris\nReason: No disk space', text)
        self.assertNotIn('runtime_revision', text)
        event.update(stream='agent.jobs', payload={'job':'j','result':{'request':{'error':'Timeout'}}})
        self.assertIn('Error: Timeout', context.brief(event, None))
        event.update(stream='checks', type='done', payload={'tests':{'passed':3,'failed':1}})
        self.assertIn('Tests:\n  Passed: 3\n  Failed: 1', context.brief(event, None))

    def test_telegram_photo_presentation_and_text_only_compatibility(self):
        photos = [
            {'file_id': 'small-id', 'width': 320, 'height': 240, 'file_size': 10000},
            {'file_id': 'large-id', 'width': 1280, 'height': 960, 'file_size': 95000},
        ]
        # 1. Captioned photo without local download: explicit photo marker + retrieval hint + caption.
        captioned = {
            'id': 'evt_p1', 'seq': 501, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000000,
            'payload': {'route': 'bound', 'message': {
                'message_id': 77, 'from': {'id': 999}, 'caption': 'Check this error', 'photo': photos,
            }},
        }
        rendered_cap = context.brief(captioned, None)
        self.assertIn('(telegram message_id 77)', rendered_cap)
        self.assertIn('[photo attached (1280x960, not downloaded): call read_event(id=501) for largest photo file_id, then telegram_download_file]', rendered_cap)
        self.assertIn('Check this error', rendered_cap)
        self.assertNotIn('[attachment]', rendered_cap)

        # 2. Uncaptioned photo without local download: explicit photo marker + retrieval hint, no [attachment].
        uncaptioned = {
            'id': 'evt_p2', 'seq': 502, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000001,
            'payload': {'route': 'bound', 'message': {
                'message_id': 78, 'from': {'id': 999}, 'photo': photos,
            }},
        }
        rendered_uncap = context.brief(uncaptioned, None)
        self.assertIn('(telegram message_id 78)', rendered_uncap)
        self.assertIn('[photo attached (1280x960, not downloaded): call read_event(id=502) for largest photo file_id, then telegram_download_file]', rendered_uncap)
        self.assertNotIn('[attachment]', rendered_uncap)

        # 3. Staged local photo (captioned and uncaptioned): shows local path directly.
        staged = {
            'id': 'evt_p3', 'seq': 503, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000002,
            'payload': {
                'route': 'bound',
                'staged_attachments': [{'kind': 'photo', 'path': '/tmp/staged/uid_photo.jpg'}],
                'message': {'message_id': 79, 'from': {'id': 999}, 'caption': 'Board photo', 'photo': photos},
            },
        }
        rendered_staged = context.brief(staged, None)
        self.assertIn('[photo attached: /tmp/staged/uid_photo.jpg] Board photo', rendered_staged)
        self.assertNotIn('not downloaded', rendered_staged)

        # 4. Text-only message: unchanged rendering with no photo marker.
        text_only = {
            'id': 'evt_p4', 'seq': 504, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000003,
            'payload': {'route': 'bound', 'message': {
                'message_id': 80, 'from': {'id': 999}, 'text': 'Plain text message',
            }},
        }
        rendered_text = context.brief(text_only, None)
        self.assertIn('Telegram message received from 999 (telegram message_id 80): Plain text message', rendered_text)
        self.assertNotIn('[photo attached', rendered_text)

        # 5. Ctrl+V PNG image sent by Telegram Desktop as message['document'] with caption!
        doc_image = {
            'id': 'evt_p5', 'seq': 505, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000004,
            'payload': {'route': 'bound', 'message': {
                'message_id': 81, 'from': {'id': 999}, 'caption': 'Look at this screenshot',
                'document': {
                    'file_id': 'doc-img-id', 'file_unique_id': 'du1',
                    'file_name': 'image_2026-12-28_13-33-18.png', 'mime_type': 'image/png', 'file_size': 92379,
                },
            }},
        }
        rendered_doc_img = context.brief(doc_image, None)
        self.assertIn('[image attached (image_2026-12-28_13-33-18.png, image/png, 90.2 KiB, not downloaded): call read_event(id=505) for document file_id, then telegram_download_file] Look at this screenshot', rendered_doc_img)

        # 6. Video and deduplicated animation+document GIF with caption.
        gif_event = {
            'id': 'evt_p6', 'seq': 506, 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'publisher': 'source:coin.telegram', 'at': 1700000005,
            'payload': {'route': 'bound', 'message': {
                'message_id': 82, 'from': {'id': 999}, 'caption': 'Loop',
                'animation': {'file_id': 'anim-1', 'file_unique_id': 'same-uid', 'file_name': 'loop.mp4', 'mime_type': 'video/mp4', 'duration': 3},
                'document': {'file_id': 'anim-1', 'file_unique_id': 'same-uid', 'file_name': 'loop.mp4', 'mime_type': 'video/mp4'},
            }},
        }
        rendered_gif = context.brief(gif_event, None)
        self.assertIn('[animation attached (loop.mp4, video/mp4, 3s, not downloaded): call read_event(id=506) for animation file_id, then telegram_download_file] Loop', rendered_gif)
        self.assertEqual(rendered_gif.count('attached'), 1)


def test_history_projection_filters_before_payload_decode(tmp_path):
    from contextlib import closing
    from cointos import storage
    root = storage.initialize(tmp_path)
    with storage.transaction(root) as db:
        for key, stream in [('a', 'direct'), ('b', 'extra.1'), ('c', 'other'), ('d', 'extra.2')]:
            db.execute("INSERT INTO events(id,stream,payload) VALUES(?,?,?)",
                       (key, stream, 'invalid' if key in ('c', 'd') else '{}'))
        storage.put(db, 'sources', 'x', {'id': 'x'})
        changed = db.total_changes
        storage.put(db, 'sources', 'x', {'id': 'x'})
        assert db.total_changes == changed
    with closing(storage.reader(root)) as db:
        setting = {'include': [{'stream': 'extra.1'}, {'stream_prefix': 'extra.'}]}
        events = context.history_events(db, setting, {'a'}, 3, 'local', None)
        assert [item['id'] for item in events] == ['a', 'b']


def test_mailbox_outbound_replies_and_handled_flags_survive_history_rebuild(tmp_path):
    from contextlib import closing
    from cointos import storage, telegram_replies
    from cointos_scheduler import context as sched_context
    root = storage.initialize(tmp_path / 'state')
    folder = tmp_path / 'agent'
    sub = {'id': 'messages.coin', 'stream': 'agent.messages', 'target': 'coin', 'enabled': True}
    with storage.transaction(root) as db:
        storage.put(db, 'subscriptions', 'messages.coin', sub)
        # 1. Inbound Hub/mailbox message #1 (answered explicitly via reply/mark_handled)
        ev_in1 = {
            'id': 'evt_in1', 'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'coin', 'text': 'Check status?', 'reply_via': 'mailbox:dashboard-chat'},
            'publisher': 'mailbox:dashboard-chat', 'at': 100.0,
        }
        db.execute(
            "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
            (ev_in1['id'], ev_in1['stream'], ev_in1['type'], json.dumps(ev_in1['payload']),
             ev_in1['publisher'], ev_in1['at'], None, 'op-in1', 'fp-in1'),
        )
        db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('del_1', 'evt_in1', 'coin', 'messages.coin', 'accepted', None, None))
        telegram_replies.track_delivery(db, ev_in1, sub)

        # 2. Unrelated pending inbound Hub/mailbox message #2 (NOT answered yet — must stay handled=false even after a later outbound send!)
        ev_in2 = {
            'id': 'evt_in2', 'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'coin', 'text': 'Unanswered second question?', 'reply_via': 'mailbox:dashboard-chat'},
            'publisher': 'mailbox:dashboard-chat', 'at': 105.0,
        }
        db.execute(
            "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
            (ev_in2['id'], ev_in2['stream'], ev_in2['type'], json.dumps(ev_in2['payload']),
             ev_in2['publisher'], ev_in2['at'], None, 'op-in2', 'fp-in2'),
        )
        db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('del_2', 'evt_in2', 'coin', 'messages.coin', 'accepted', None, None))
        telegram_replies.track_delivery(db, ev_in2, sub)

        # 3. Agent's own outbound reply on mailbox.dashboard-chat answering ONLY evt_in1
        db.execute(
            "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
            ('evt_out1', 'mailbox.dashboard-chat', 'message.sent',
             json.dumps({'to': 'mailbox:dashboard-chat', 'text': 'All green!', 'reply_to': 'evt_in1'}),
             'coin', 110.0, 'evt_in1', 'op-out1', 'fp-out1'),
        )
        # 4. Agent's own proactive outbound message on user.messages (no Telegram outbox receipt!)
        db.execute(
            "INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
            ('evt_user_out', 'user.messages', 'message.sent',
             json.dumps({'to': 'user', 'text': 'Proactive heads-up'}),
             'coin', 115.0, None, 'op-uout', 'fp-uout'),
        )
        marked = telegram_replies.mark_handled(db, 'coin', ['evt_in1'], reply_event_id='evt_out1', now=110.0)
        assert marked == {'handled': ['evt_in1'], 'already_handled': []}

    # Hosted rollover path: history_events(location='hosted', provider='github-copilot') -> packet(context.refreshed) -> scheduler.context.project
    with closing(storage.reader(root)) as db:
        delivered = context.delivered_event_ids(db, 'coin')
        assert {'evt_in1', 'evt_in2', 'evt_out1', 'evt_user_out'} <= delivered
        assert 'evt_out1' not in context.delivered_event_ids(db, 'coin', execution='event_child_1')
        assert 'evt_user_out' not in context.delivered_event_ids(db, 'coin', execution='event_child_1')
        hist_cfg = {'max_events': 20, 'trim_events': 10}
        last_seq = db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
        hosted_events = context.history_events(db, context.policy(hist_cfg), delivered, last_seq, 'hosted', 'github-copilot')

    wake = {
        'id': 'context_refresh_test', 'seq': last_seq + 1,
        'stream': 'agent.lifecycle', 'type': 'context.refreshed',
        'publisher': 'coin', 'at': 120.0,
        'payload': {'previous': 'exec_old', 'handoff': 'Continue work.'},
    }
    pkt = context.packet(
        folder, {'id': 'coin', 'event_history': hist_cfg},
        hosted_events, wake, delivered_ids=delivered, job_root=root, flag_identity='coin',
    )
    projected = sched_context.project({'messages': [{'role': 'user', 'content': pkt['text']}]}, pkt)
    proj_text = '\n'.join(m['content'] for m in projected['messages'] if isinstance(m.get('content'), str))

    # Answered evt_in1 has handled=true and NO "Reply here" nudge; both outbound delivery receipts are present
    assert 'handled=true] Check status?' in proj_text
    assert 'mailbox.dashboard-chat message.sent @coin] Delivered to user (in reply to evt_in1): All green!' in proj_text
    assert 'user.messages message.sent @coin] Delivered to user: Proactive heads-up' in proj_text
    # Unrelated pending evt_in2 stays handled=false (NOT falsely marked handled by later outbound send) and recommends reply(...)
    assert 'handled=false] Reply here with reply(message_ids=["evt_in2"], text=...) or send_message(to="mailbox:dashboard-chat", reply_to="evt_in2", text=...). Message: Unanswered second question?' in proj_text
    assert 'Context refreshed. Resume from this handoff: Continue work.' in proj_text

    # Explicit empty refresh (no event_history policy) preserves handoff only
    empty_pkt = context.packet(
        tmp_path / 'empty_agent', {'id': 'coin'},
        hosted_events, wake, delivered_ids=delivered, job_root=root, flag_identity='coin',
    )
    assert empty_pkt['context']['history'] == []
    assert 'Continue work.' in empty_pkt['text']


def test_immediate_message_mailbox_dashboard_chat(tmp_path):
    attachments = [{'id': 'att_1', 'name': 'trace.log', 'size': 42, 'mime_type': 'text/plain'}]
    reply_preview = {'id': 'evt_prev', 'text': 'Earlier question'}
    stored = {
        'id': 'evt_mb_1', 'seq': 10, 'at': 1700000000,
        'stream': 'agent.messages', 'type': 'message.sent',
        'publisher': 'mailbox:dashboard-chat',
        'payload': {
            'to': 'coin',
            'text': '!i  \n stop everything now',
            'reply_via': 'mailbox:dashboard-chat',
            'attachments': attachments,
            'reply_preview': reply_preview,
        },
    }
    snapshot = json.loads(json.dumps(stored))

    projected = context.immediate_message(stored)
    assert projected is not None
    assert projected is not stored
    assert projected['payload'] is not stored['payload']
    assert projected['payload']['text'] == 'stop everything now'
    assert projected['payload']['reply_via'] == 'mailbox:dashboard-chat'
    assert projected['payload']['attachments'] == attachments
    assert projected['payload']['reply_preview'] == reply_preview
    assert projected['payload']['to'] == 'coin'
    # Stored event must remain completely unmutated.
    assert stored == snapshot

    # Packet projection strips !i from delivered text while preserving attachments without mutating stored.
    pkt = context.packet(tmp_path / 'agent', {'id': 'coin'}, [stored], stored)
    assert 'stop everything now' in pkt['text']
    assert 'trace.log (42 bytes)' in pkt['text']
    assert '!i' not in pkt['text']
    assert stored == snapshot

    # Normal non-!i mailbox message returns None.
    normal = {**stored, 'payload': {**stored['payload'], 'text': 'regular message'}}
    assert context.immediate_message(normal) is None

    # Guard conditions: wrong stream, wrong type, non-mailbox publisher, mismatched/missing reply_via, non-str text.
    assert context.immediate_message({**stored, 'stream': 'mailbox.dashboard-chat'}) is None
    assert context.immediate_message({**stored, 'type': 'message.received'}) is None
    assert context.immediate_message({
        **stored, 'publisher': 'coin', 'payload': {**stored['payload'], 'reply_via': 'coin'},
    }) is None
    assert context.immediate_message({
        **stored, 'payload': {**stored['payload'], 'reply_via': 'mailbox:other'},
    }) is None
    assert context.immediate_message({
        **stored, 'payload': {k: v for k, v in stored['payload'].items() if k != 'reply_via'},
    }) is None
    assert context.immediate_message({
        **stored, 'payload': {**stored['payload'], 'text': None},
    }) is None


def test_immediate_message_telegram_preserved():
    stored = {
        'id': 'evt_tg_1', 'seq': 11, 'at': 1700000001,
        'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
        'publisher': 'source:coin.telegram',
        'payload': {
            'route': 'bound',
            'message': {
                'message_id': 99,
                'text': '!i  \n hold on',
                'entities': [
                    {'offset': 0, 'length': 2, 'type': 'bold'},
                    {'offset': 3, 'length': 6, 'type': 'italic'},
                    {'offset': 6, 'length': 4, 'type': 'code'},
                ],
            },
        },
    }
    snapshot = json.loads(json.dumps(stored))

    projected = context.immediate_message(stored)
    assert projected is not None
    assert projected['payload']['message']['text'] == 'hold on'
    assert projected['payload']['event']['text'] == 'hold on'
    # Shift is len('!i  \n hold on') - len('hold on') == 6.
    assert projected['payload']['message']['entities'] == [
        {'offset': 0, 'length': 3, 'type': 'italic'},
        {'offset': 0, 'length': 4, 'type': 'code'},
    ]
    assert stored == snapshot

    # Caption + caption_entities support preserved.
    captioned = {
        **stored,
        'payload': {
            'route': 'bound',
            'message': {
                'message_id': 100,
                'caption': '!i look here',
                'caption_entities': [{'offset': 3, 'length': 4, 'type': 'bold'}],
            },
        },
    }
    proj_cap = context.immediate_message(captioned)
    assert proj_cap is not None
    assert proj_cap['payload']['message']['caption'] == 'look here'
    assert proj_cap['payload']['message']['caption_entities'] == [{'offset': 0, 'length': 4, 'type': 'bold'}]

    # Non-!i, unbound, and non-source publisher Telegram events return None.
    assert context.immediate_message({
        **stored, 'payload': {'route': 'bound', 'message': {'message_id': 101, 'text': 'hello'}},
    }) is None
    assert context.immediate_message({
        **stored, 'payload': {**stored['payload'], 'route': 'unbound'},
    }) is None
    assert context.immediate_message({**stored, 'publisher': 'mailbox:dashboard-chat'}) is None


def test_reset_context_tool_takes_no_args_and_emits_empty_handoff_refreshed_event(tmp_path):
    import asyncio
    from contextlib import closing
    import pytest
    from cointos import mcp, service as cointos_service, storage

    root = storage.initialize(tmp_path / 'state')
    with storage.transaction(root) as db:
        storage.put(db, 'stations', 'st1', {'id': 'st1', 'directory': str(tmp_path)})
        storage.put(db, 'identities', 'coin', {
            'id': 'coin', 'station': 'st1', 'instance': 'exec_1',
            'state': 'active', 'publish': ['*'], 'definition': {'name': 'Coin'},
        })
        storage.put(db, 'actors', 'exec_1', {'execution': 'exec_1', 'identity': 'coin', 'ephemeral': False})

    svc = {'root': root, 'config': {}}
    actor = {'execution': 'exec_1', 'identity': 'coin', 'ephemeral': False}

    # Schema takes no arguments and rejects additionalProperties.
    schema = next(t for t in mcp.TOOLS if t['name'] == 'reset_context')
    assert schema['inputSchema']['properties'] == {}
    assert schema['inputSchema']['additionalProperties'] is False

    from unittest import mock
    async def fake_runtime(s, action, body=None):
        return {'instance': {'id': 'exec_1', 'state': 'running'}, 'phase': 'running', 'revision': 1, 'requests': []}

    with mock.patch.object(cointos_service, 'runtime', side_effect=fake_runtime):
        # Passing handoff is rejected as a validation error.
        with pytest.raises(ValueError, match='no arguments'):
            asyncio.run(cointos_service.tool(svc, actor, 'reset_context', {'handoff': 'filler'}))

        # Calling with no arguments accepts a genuinely empty handoff.
        receipt = asyncio.run(cointos_service.tool(svc, actor, 'reset_context', {}))
    assert receipt['accepted'] is True
    assert receipt['state'] == 'refresh_pending'
    with closing(storage.reader(root)) as db:
        cc = storage.get(db, 'context_controls', 'coin')
        assert cc is not None and cc['handoff'] == '' and cc['state'] == 'requested'

    # The context.refreshed observation carries empty handoff and renders zero handoff prose.
    wake = {
        'id': 'context_refresh_reset', 'seq': 1, 'stream': 'agent.lifecycle',
        'type': 'context.refreshed', 'publisher': 'coin', 'at': 1000.0,
        'payload': {'previous': 'exec_1', 'handoff': ''},
    }
    rendered = context.brief(wake, None)
    assert 'agent.lifecycle context.refreshed @coin] Context reset.' in rendered
    assert 'Resume from this handoff' not in rendered


def test_packet_does_not_leak_reply_tracker_banner(tmp_path):
    from cointos import reply_tracking, storage

    root = storage.initialize(tmp_path / 'state')
    folder = tmp_path / 'agent'
    sub = {'id': 'messages.coin', 'stream': 'agent.messages', 'target': 'coin', 'enabled': True}
    ev = {
        'id': 'evt_u1', 'seq': 1, 'stream': 'agent.messages', 'type': 'message.sent',
        'publisher': 'mailbox:dashboard-chat', 'at': 100.0,
        'payload': {'to': 'coin', 'text': 'Hi', 'reply_via': 'mailbox:dashboard-chat'},
    }
    with storage.transaction(root) as db:
        storage.put(db, 'subscriptions', 'messages.coin', sub)
        reply_tracking.track_delivery(db, ev, sub)
    wake = {
        'id': 'evt_job', 'seq': 2, 'stream': 'agent.jobs', 'type': 'job.completed',
        'publisher': 'runtime', 'at': 110.0, 'payload': {'job': 'j1', 'result': 'done'},
    }
    pkt = context.packet(
        folder, {'id': 'coin', 'event_history': {'max_events': 20, 'trim_events': 10}},
        [ev], wake, delivered_ids={'evt_u1'}, job_root=root, flag_identity='coin',
    )
    assert '[ACTION REQUIRED — REPLY FIRST]' not in pkt['text']
