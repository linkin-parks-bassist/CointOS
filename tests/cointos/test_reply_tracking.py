"""Focused tests for backend-agnostic reply tracking with zero Telegram sources configured."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cointos import chat, context as event_context, mcp, reply_tracking, service, storage as dbs, telegram_replies


class HubOnlyReplyTrackingTests(unittest.IsolatedAsyncioTestCase):
    """Verify Hub/mailbox reply tracking works identically with zero Telegram streams or sources."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        # Configure only backend-agnostic reply_timeout_seconds; no Telegram streams or sources exist.
        self.svc = {'root': self.root, 'config': {'reply_timeout_seconds': 300.0}}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': self.temp.name})
            dbs.put(db, 'identities', 'hub_agent', {
                'id': 'hub_agent', 'instance': 'exec_hub_1', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local',
                'publish': ['*'], 'definition': {},
            })
            dbs.put(db, 'actors', 'exec_hub_1', {
                'execution': 'exec_hub_1', 'identity': 'hub_agent', 'ephemeral': False,
            })
            dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages'})
            dbs.put(db, 'subscriptions', 'messages.hub_agent', {
                'id': 'messages.hub_agent', 'stream': 'agent.messages', 'type': 'message.sent',
                'target': 'hub_agent', 'equals': {'payload.to': 'hub_agent'},
            })
        self.actor = {'execution': 'exec_hub_1', 'identity': 'hub_agent', 'ephemeral': False}

    async def _fake_runtime(self, _svc, path, _body=None):
        ident = path.split('/')[1] if path.startswith('instances/') else 'exec_hub_1'
        return {'instance': {'id': ident, 'state': 'running'}, 'phase': 'running', 'revision': 1, 'requests': []}

    def _publish_hub(self, text, *, at=1000.0, op_id=None):
        body = {
            'stream': 'agent.messages',
            'type': 'message.sent',
            'at': at,
            'payload': {'to': 'hub_agent', 'text': text, 'reply_via': chat.ADDRESS},
        }
        if op_id:
            body['id'] = op_id
        return service.publish(self.svc, body, chat.ADDRESS)

    async def test_hub_handled_flags_and_reply_roundtrip_without_telegram(self):
        ev1 = self._publish_hub('First Hub question', at=1000.0, op_id='hub-1')
        ev2 = self._publish_hub('Second Hub question', at=1005.0, op_id='hub-2')
        ev_peer = service.publish(self.svc, {
            'stream': 'agent.messages', 'type': 'message.sent', 'at': 1010.0,
            'payload': {'to': 'hub_agent', 'text': 'Peer note'},
        }, 'peer_agent')

        with contextlib.closing(dbs.reader(self.root)) as db:
            flags_before = reply_tracking.event_flags(db, 'hub_agent', [ev1, ev2, ev_peer])
        self.assertEqual(flags_before, {
            ev1['id']: {'handled': False},
            ev2['id']: {'handled': False},
        })

        folder = self.root / 'identities' / 'hub_agent'
        definition = {
            'id': 'hub_agent', 'station': 'st', 'backend': 'local',
            'event_history': {'max_events': 20, 'trim_events': 10},
        }
        wake = {
            'id': 'wake_1', 'seq': 999, 'stream': 'agent.lifecycle', 'type': 'context.refreshed',
            'publisher': 'hub_agent', 'at': 1020.0, 'payload': {'handoff': 'resume'},
        }
        delivered = {ev1['id'], ev2['id'], ev_peer['id']}

        with mock.patch('cointos.context.knowledge.bootstrap'), \
             mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt_before = event_context.packet(
                folder, definition, [ev1, ev2, ev_peer], wake,
                delivered_ids=delivered, flag_identity='hub_agent', job_root=self.root,
            )
            hist_before = [m['content'] for m in pkt_before['context']['history']]
            self.assertIn('handled=false]', hist_before[0])
            self.assertIn('handled=false]', hist_before[1])
            self.assertNotIn('handled=', hist_before[2])

            with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
                res = await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev1['id']],
                    'text': 'Hub answer 1',
                })
                self.assertTrue(res['ok'])
                self.assertEqual(res['to'], chat.ADDRESS)
                self.assertEqual(res['handled'], [ev1['id']])
                self.assertEqual(res['already_handled'], [])
                self.assertTrue(res['sent'])

                # Repeating reply on ev1 reports already_handled while still delivering follow-up text.
                res_again = await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev1['id']],
                    'text': 'Hub follow-up',
                })
                self.assertEqual(res_again['handled'], [])
                self.assertEqual(res_again['already_handled'], [ev1['id']])
                self.assertTrue(res_again['sent'])

            pkt_after = event_context.packet(
                folder, definition, [ev1, ev2, ev_peer], wake,
                delivered_ids=delivered, flag_identity='hub_agent', job_root=self.root,
            )
            hist_after = [m['content'] for m in pkt_after['context']['history']]
            self.assertEqual(len(hist_after), 3)
            self.assertIn('handled=true]', hist_after[0])
            self.assertIn('handled=false]', hist_after[1])
            self.assertNotIn('handled=', hist_after[2])

        self.assertEqual(
            [m['text'] for m in chat.inbox(self.root, 0, 0)['messages']],
            ['Hub answer 1', 'Hub follow-up'],
        )

    async def test_hub_silent_reply_empty_and_omitted_text_marks_handled_without_sending(self):
        ev1 = self._publish_hub('Silent empty text', at=1000.0, op_id='hub-silent-1')
        ev2 = self._publish_hub('Silent omitted text', at=1005.0, op_id='hub-silent-2')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            r1 = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev1['id']],
                'text': '',
            })
            r2 = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev2['id']],
            })

        for res, ev in ((r1, ev1), (r2, ev2)):
            self.assertTrue(res['ok'])
            self.assertTrue(res['accepted'])
            self.assertEqual(res['handled'], [ev['id']])
            self.assertEqual(res['already_handled'], [])
            self.assertIsNone(res['sent'])

        self.assertEqual(chat.inbox(self.root, 0, 0)['messages'], [])
        self.assertEqual(reply_tracking.check_unhandled(self.svc, service.publish, now=5000.0), [])

        with contextlib.closing(dbs.reader(self.root)) as db:
            flags = reply_tracking.event_flags(db, 'hub_agent', [ev1, ev2])
        self.assertEqual(flags, {ev1['id']: {'handled': True}, ev2['id']: {'handled': True}})

    async def test_hub_escalation_reminders_with_backend_agnostic_timeout_and_payload(self):
        ev = self._publish_hub('Please check the build', at=1000.0, op_id='hub-esc-1')

        # Plain send_message without reply_to does NOT clear the unhandled state.
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            await service.tool(self.svc, self.actor, 'send_message', {
                'to': chat.ADDRESS, 'text': 'Unlinked update',
            })

        # Before 300s reply_timeout_seconds: no escalation.
        self.assertEqual(reply_tracking.check_unhandled(self.svc, service.publish, now=1299.0), [])

        # At 300s: escalation fires with backend-agnostic kind and mailbox channel label.
        emitted = reply_tracking.check_unhandled(self.svc, service.publish, now=1300.0)
        self.assertEqual(len(emitted), 1)
        payload = emitted[0]['payload']
        self.assertEqual(payload['to'], 'hub_agent')
        self.assertEqual(payload['kind'], 'user_message.unhandled')
        self.assertTrue(payload['text'].startswith('Unhandled user message(s) exceeded the reply timeout:\n'))
        self.assertIn(f'- {chat.ADDRESS} message {ev["id"]} (unhandled for 5m)', payload['text'])
        self.assertNotIn('Telegram', payload['text'])
        self.assertEqual(len(payload['unhandled']), 1)
        self.assertEqual(payload['unhandled'][0]['channel'], chat.ADDRESS)
        self.assertEqual(payload['unhandled'][0]['event_id'], ev['id'])
        self.assertEqual(payload['unhandled'][0]['age_seconds'], 300)

        # Does not re-fire before another 300s interval; re-fires at +300s.
        self.assertEqual(reply_tracking.check_unhandled(self.svc, service.publish, now=1599.0), [])
        emitted2 = reply_tracking.check_unhandled(self.svc, service.publish, now=1600.0)
        self.assertEqual(len(emitted2), 1)

        # Stopped identity is not escalated.
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'hub_agent')
            ident['state'] = 'stopped'
            dbs.put(db, 'identities', 'hub_agent', ident)
        self.assertEqual(reply_tracking.check_unhandled(self.svc, service.publish, now=3000.0), [])

    def test_timeout_config_precedence_and_helpers(self):
        self.assertEqual(reply_tracking.KIND, 'telegram_reply_state')
        self.assertEqual(telegram_replies.KIND, 'telegram_reply_state')
        self.assertEqual(reply_tracking.reply_timeout_seconds({}), 180.0)
        self.assertEqual(reply_tracking.reply_timeout_seconds({'telegram_reply_timeout_seconds': 420}), 420.0)
        self.assertEqual(
            reply_tracking.reply_timeout_seconds({'reply_timeout_seconds': 180, 'telegram_reply_timeout_seconds': 420}),
            180.0,
        )

        tg_ev = {
            'id': 'evt_tg1', 'stream': 'telegram.coin.inbox', 'type': 'telegram.message',
            'payload': {'route': 'bound', 'message': {'message_id': 99}},
        }
        mb_ev = {
            'id': 'evt_mb1', 'stream': 'agent.messages', 'type': 'message.sent',
            'publisher': 'mailbox:dashboard-chat',
            'payload': {'to': 'coin', 'text': 'hi', 'reply_via': 'mailbox:dashboard-chat'},
        }
        self.assertEqual(reply_tracking.telegram_message_id(tg_ev), 99)
        self.assertIsNone(reply_tracking.telegram_message_id(mb_ev))
        self.assertEqual(reply_tracking.mailbox_channel(mb_ev), 'mailbox:dashboard-chat')
        self.assertIsNone(reply_tracking.mailbox_channel(tg_ev))

        tg_rec = {'message_id': 99, 'event_id': 'evt_tg1'}
        mb_rec = {'message_id': 'evt_mb1', 'event_id': 'evt_mb1', 'channel': 'mailbox:dashboard-chat'}
        self.assertEqual(reply_tracking.channel_label(tg_rec), 'telegram')
        self.assertEqual(reply_tracking.channel_label(mb_rec), 'mailbox:dashboard-chat')
        self.assertEqual(
            reply_tracking.format_unhandled_line(tg_rec, 600),
            '- telegram message_id 99 (event evt_tg1, unhandled for 10m)',
        )
        self.assertEqual(
            reply_tracking.format_unhandled_line(mb_rec, 600),
            '- mailbox:dashboard-chat message evt_mb1 (unhandled for 10m)',
        )

    async def test_hub_reply_with_attachments_with_and_without_text(self):
        ev_with_text = self._publish_hub('Send report with caption', at=1000.0, op_id='hub-att-1')
        ev_omitted_text = self._publish_hub('Send chart without text', at=1005.0, op_id='hub-att-2')
        ev_empty_text = self._publish_hub('Send note with empty text', at=1010.0, op_id='hub-att-3')

        station_dir = Path(self.temp.name)
        report = station_dir / 'report.txt'
        report.write_text('report payload')
        chart = station_dir / 'chart.png'
        chart.write_bytes(b'\x89PNG\r\n\x1a\nchart-bytes')
        note = station_dir / 'note.txt'
        note.write_text('note payload')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            r_text = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev_with_text['id']],
                'text': 'Here is the report',
                'attachments': [{'path': str(report)}],
            })
            r_omitted = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev_omitted_text['id']],
                'attachments': [{'path': str(chart)}],
            })
            r_empty = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev_empty_text['id']],
                'text': '',
                'attachments': [{'path': str(note)}],
            })

        for res, ev in ((r_text, ev_with_text), (r_omitted, ev_omitted_text), (r_empty, ev_empty_text)):
            self.assertTrue(res['ok'])
            self.assertTrue(res['accepted'])
            self.assertEqual(res['to'], chat.ADDRESS)
            self.assertEqual(res['delivery'], 'delivered')
            self.assertEqual(res['handled'], [ev['id']])
            self.assertEqual(res['already_handled'], [])
            self.assertTrue(res['sent'])

        outbound = [m for m in chat.history(self.root, 'hub_agent', 0) if m['publisher'] == 'hub_agent']
        self.assertEqual([m['text'] for m in outbound], ['Here is the report', '', ''])
        self.assertEqual([m['attachments'][0]['name'] for m in outbound], ['report.txt', 'chart.png', 'note.txt'])
        self.assertEqual([m['reply_to'] for m in outbound], [ev_with_text['id'], ev_omitted_text['id'], ev_empty_text['id']])

    async def test_reply_rejects_attachments_on_non_mailbox_routes(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'user.messages', {'id': 'user.messages'})
            dbs.put(db, 'streams', 'telegram.hub_agent.inbox', {'id': 'telegram.hub_agent.inbox'})
            dbs.put(db, 'subscriptions', 'hub_agent.tg', {
                'id': 'hub_agent.tg', 'stream': 'telegram.hub_agent.inbox', 'target': 'hub_agent',
                'equals': {'payload.route': 'bound'},
            })
            dbs.put(db, 'identities', 'peer_agent', {
                'id': 'peer_agent', 'instance': 'exec_peer_1', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local', 'publish': ['*'], 'definition': {},
            })

        ev_tg = service.publish(self.svc, {
            'stream': 'telegram.hub_agent.inbox', 'type': 'telegram.message', 'at': 1000.0,
            'payload': {'route': 'bound', 'message': {'message_id': 77, 'from': {'id': 7}, 'text': 'tg msg'}},
        }, 'source:hub_agent.telegram')
        ev_peer = service.publish(self.svc, {
            'stream': 'agent.messages', 'type': 'message.sent', 'at': 1005.0,
            'payload': {'to': 'hub_agent', 'text': 'Peer question'},
        }, 'peer_agent')

        sample = Path(self.temp.name) / 'sample.txt'
        sample.write_text('hello')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            with self.assertRaisesRegex(ValueError, 'Attachments require mailbox:dashboard-chat'):
                await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [77],
                    'text': 'tg with file',
                    'attachments': [{'path': str(sample)}],
                })
            with self.assertRaisesRegex(ValueError, 'Attachments require mailbox:dashboard-chat'):
                await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [77],
                    'attachments': [{'path': str(sample)}],
                })
            with self.assertRaisesRegex(ValueError, 'Attachments require'):
                await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev_peer['id']],
                    'text': 'peer with file',
                    'attachments': [{'path': str(sample)}],
                })
            with self.assertRaisesRegex(ValueError, 'attachments must be a list'):
                await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev_peer['id']],
                    'attachments': str(sample),
                })

        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(dbs.events(db, 'user.messages'), [])
            self.assertEqual(reply_tracking.event_flags(db, 'hub_agent', [ev_tg]), {ev_tg['id']: {'handled': False}})
            peer_replies = [e for e in dbs.events(db, 'agent.messages') if e['publisher'] == 'hub_agent']
            self.assertEqual(peer_replies, [])

    async def test_mailbox_delivery_receipt_accuracy_and_mcp_metadata(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'user.messages', {'id': 'user.messages'})
            dbs.put(db, 'identities', 'peer_agent', {
                'id': 'peer_agent', 'instance': 'exec_peer_1', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local', 'publish': ['*'], 'definition': {},
            })
        ev_hub = self._publish_hub('Ping from Hub', at=1000.0, op_id='hub-deliv-1')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            direct = await service.tool(self.svc, self.actor, 'send_message', {
                'to': chat.ADDRESS, 'text': 'Direct Hub message', 'id': 'hub-op-1',
            })
            direct_retry = await service.tool(self.svc, self.actor, 'send_message', {
                'to': chat.ADDRESS, 'text': 'Direct Hub message', 'id': 'hub-op-1',
            })
            hub_reply = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev_hub['id']], 'text': 'Reply to Hub',
            })
            user_reply = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [99], 'text': 'Reply to external user',
            })
            peer_send = await service.tool(self.svc, self.actor, 'send_message', {
                'to': 'peer_agent', 'text': 'Peer message',
            })

        self.assertEqual(direct['delivery'], 'delivered')
        self.assertEqual(direct_retry['delivery'], 'delivered')
        self.assertEqual(direct_retry['id'], direct['id'])
        self.assertEqual(hub_reply['delivery'], 'delivered')
        self.assertEqual(user_reply['delivery'], 'queued')
        self.assertEqual(peer_send['delivery'], 'queued')
        self.assertTrue(peer_send['ok'])

        tools_by_name = {t['name']: t for t in mcp.TOOLS}
        self.assertEqual(
            tools_by_name['reply']['inputSchema']['properties']['attachments'],
            tools_by_name['send_message']['inputSchema']['properties']['attachments'],
        )
        for name in ('attachment_route', 'attachment_route_stop', 'attachment_status', 'attachment_retry'):
            self.assertIn('Backend-agnostic', tools_by_name[name]['description'])

    async def test_fresh_pending_delivery_projects_before_stream_directive(self):
        with dbs.transaction(self.root) as db:
            chat.ensure_mailbox(db)
        ev = self._publish_hub('Fresh mailbox delivery', at=1000.0, op_id='hub-fresh-1')
        with dbs.transaction(self.root) as db:
            row = dict(db.execute('SELECT * FROM deliveries WHERE event=?', (ev['id'],)).fetchone())
        folder = self.root / 'identities' / 'hub_agent'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'agent.json').write_text(json.dumps({}))
        posted = []

        async def fake_runtime(_svc, path, body=None):
            if path.endswith('/status'):
                return {
                    'revision': 1, 'phase': 'idle', 'requests': [],
                    'instance': {'id': 'exec_hub_1', 'state': 'idle', 'awaiting_event': False},
                }
            if path.endswith('/inputs') and body is not None:
                posted.append(body)
                return {'request': {'id': body['id']}}
            return {}

        with mock.patch.object(service, 'runtime', side_effect=fake_runtime), \
             mock.patch.object(event_context, 'configuration', return_value=({'instructions': 'inst'}, 'inst')):
            await service.deliver(self.svc, row)

        self.assertEqual(len(posted), 1)
        self.assertIn('[ACTION REQUIRED — REPLY FIRST]', posted[0]['text'])
        self.assertIn(ev['id'], posted[0]['text'])
        with contextlib.closing(dbs.reader(self.root)) as db:
            saved = db.execute('SELECT status,error FROM deliveries WHERE id=?', (row['id'],)).fetchone()
        self.assertEqual(saved['status'], 'accepted')
        self.assertIsNone(saved['error'])

    def test_stream_declared_delivery_directive_renders_for_mailbox_and_telegram(self):
        with dbs.transaction(self.root) as db:
            chat.ensure_mailbox(db)
            dbs.put(db, 'streams', 'telegram.hub_agent.inbox', {
                'id': 'telegram.hub_agent.inbox', 'delivery_directive': chat.REPLY_FIRST_DIRECTIVE,
            })
        hub_ev = {
            'id': 'evt_hub_1', 'stream': 'agent.messages', 'type': 'message.sent',
            'publisher': 'mailbox:dashboard-chat',
            'payload': {'to': 'hub_agent', 'text': 'hi', 'reply_via': 'mailbox:dashboard-chat'},
        }
        tg_ev = {
            'id': 'evt_tg_1', 'stream': 'telegram.hub_agent.inbox', 'type': 'telegram.message',
            'publisher': 'source:hub_agent.telegram',
            'payload': {'route': 'bound', 'message': {'message_id': 888, 'text': 'hi'}},
        }
        peer_ev = {
            'id': 'evt_peer_1', 'stream': 'agent.messages', 'type': 'message.sent',
            'publisher': 'other-agent',
            'payload': {'to': 'hub_agent', 'text': 'internal'},
        }
        with contextlib.closing(dbs.reader(self.root)) as db:
            agent_stream = dbs.get(db, 'streams', 'agent.messages') or {'id': 'agent.messages'}
            tg_stream = dbs.get(db, 'streams', 'telegram.hub_agent.inbox')
            gate_state = {}
            hub_line = service.delivery_directive(agent_stream, hub_ev, db=db, persistent=True, state=gate_state, recipient='hub_agent', now=1000.0)
            # Mid-burst follow-up within 300s cooldown rides silently.
            hub_burst = service.delivery_directive(agent_stream, hub_ev, db=db, persistent=True, state=gate_state, recipient='hub_agent', now=1060.0)
            # After 300s cooldown elapses, the reminder fires again.
            hub_after = service.delivery_directive(agent_stream, hub_ev, db=db, persistent=True, state=gate_state, recipient='hub_agent', now=1301.0)
            tg_line = service.delivery_directive(tg_stream, tg_ev, db=db, persistent=True, state=gate_state, recipient='hub_agent', now=1000.0)
            peer_line = service.delivery_directive(agent_stream, peer_ev, db=db, persistent=True, state=gate_state, recipient='hub_agent', now=1000.0)
            child_line = service.delivery_directive(agent_stream, hub_ev, db=db, persistent=False, state=gate_state, recipient='hub_agent', now=1000.0)
        self.assertIn('[ACTION REQUIRED — REPLY FIRST]', hub_line)
        self.assertIn('"message_ids": ["evt_hub_1"]', hub_line)
        self.assertIsNone(hub_burst)
        self.assertIn('[ACTION REQUIRED — REPLY FIRST]', hub_after)
        self.assertIn('[ACTION REQUIRED — REPLY FIRST]', tg_line)
        self.assertIn('"message_ids": [888]', tg_line)
        self.assertIsNone(peer_line)
        self.assertIsNone(child_line)

    async def test_unknown_evt_ids_rejected_before_send_or_tombstone(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'user.messages', {'id': 'user.messages'})
            chat.ensure_mailbox(db)
        real_ev = self._publish_hub('Real inbound', at=1000.0, op_id='hub-real-1')
        real_id = real_ev['id']
        short_typo = real_id[:-1]  # 35 chars
        same_len_typo = real_id[:-1] + ('0' if real_id[-1] != '0' else '1')  # 36 chars, wrong ID

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            # 1. Silent reply with 35-char typo -> rejected, includes canonical unhandled ID, no tombstone.
            with self.assertRaises(ValueError) as ctx1:
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [short_typo], 'text': ''})
            self.assertIn(short_typo, str(ctx1.exception))
            self.assertIn(real_id, str(ctx1.exception))

            # 2. Visible reply with same-length 36-char typo -> rejected BEFORE any user.messages fallback.
            with self.assertRaises(ValueError) as ctx2:
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [same_len_typo], 'text': 'Should not send'})
            self.assertIn(same_len_typo, str(ctx2.exception))

            # 3. Mixed valid + invalid batch -> rejected atomically; real_id stays unhandled.
            with self.assertRaises(ValueError) as ctx3:
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [real_id, same_len_typo], 'text': 'No partial'})
            self.assertIn(same_len_typo, str(ctx3.exception))

        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(dbs.events(db, 'user.messages'), [])
            self.assertIsNone(dbs.get(db, reply_tracking.KIND, f'hub_agent:{short_typo}'))
            self.assertIsNone(dbs.get(db, reply_tracking.KIND, f'hub_agent:{same_len_typo}'))
            self.assertEqual(reply_tracking.event_flags(db, 'hub_agent', [real_ev]), {real_id: {'handled': False}})

        # 4. Exact canonical ID succeeds and marks handled.
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            ok = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [real_id], 'text': ''})
        self.assertEqual(ok['handled'], [real_id])
        self.assertEqual(ok['already_handled'], [])

    async def test_seeded_legacy_phantom_tombstone_rejected_in_silent_visible_and_mixed_replies(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'user.messages', {'id': 'user.messages'})
            chat.ensure_mailbox(db)
        real_ev = self._publish_hub('Genuine inbound', at=1000.0, op_id='hub-real-phantom')
        real_id = real_ev['id']
        phantom_id = real_id[:-1]  # 35-char pre-fix phantom tombstone
        with dbs.transaction(self.root) as db:
            dbs.put(db, reply_tracking.KIND, f'hub_agent:{phantom_id}', {
                'id': f'hub_agent:{phantom_id}',
                'identity': 'hub_agent',
                'stream': 'agent.messages',
                'event_id': phantom_id,
                'message_id': None,
                'received_at': 1005.0,
                'handled_at': 1005.0,
                'escalated_at': None,
                'escalation_count': 0,
                'reply_event_id': None,
            })

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            # Silent reply against seeded phantom row -> rejected (NOT already_handled).
            with self.assertRaises(ValueError) as ctx_silent:
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [phantom_id], 'text': ''})
            self.assertIn(phantom_id, str(ctx_silent.exception))
            self.assertIn(real_id, str(ctx_silent.exception))

            # Visible reply against seeded phantom row -> rejected BEFORE any user.messages fallback.
            with self.assertRaises(ValueError):
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [phantom_id], 'text': 'No fallback'})

            # Mixed [real_id, phantom_id] -> rejected atomically; real_id stays unhandled.
            with self.assertRaises(ValueError):
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [real_id, phantom_id], 'text': 'No partial'})

        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(dbs.events(db, 'user.messages'), [])
            self.assertEqual(reply_tracking.event_flags(db, 'hub_agent', [real_ev]), {real_id: {'handled': False}})

        # Genuine real_id still succeeds cleanly.
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            ok = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [real_id], 'text': ''})
        self.assertEqual(ok['handled'], [real_id])

    def test_mixed_channel_unhandled_warning_separates_reply_hints(self):
        import time
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'telegram.hub_agent.inbox', {'id': 'telegram.hub_agent.inbox'})
            tg_ev = service.publish_tx(
                db, 'telegram.hub_agent.inbox', 'telegram.message',
                {'route': 'bound', 'message': {'message_id': 42, 'text': 'Hi from Telegram'}},
                'source:hub_agent.telegram', 'op-tg-mix', at=1000.0,
            )
            reply_tracking.track_delivery(db, tg_ev, {'target': 'hub_agent'})
        hub_ev = self._publish_hub('Hi from Hub', at=1001.0, op_id='op-hub-mix')

        emitted = reply_tracking.check_unhandled(self.svc, service.publish, now=1700.0)
        self.assertEqual(len(emitted), 1)
        text = emitted[0]['payload']['text']
        self.assertIn('reply to each channel separately', text)
        self.assertIn('telegram: reply(message_ids=[42], text="...")', text)
        self.assertIn(f"mailbox:dashboard-chat: reply(message_ids=['{hub_ev['id']}'], text=\"...\")", text)

    async def test_voice_transcription_dictated_message_uses_single_handled_authority(self):
        ev_voice = service.publish(self.svc, {
            'stream': 'agent.messages',
            'type': 'message.sent',
            'at': 1000.0,
            'id': 'hub-voice-1',
            'payload': {
                'to': 'hub_agent',
                'text': 'Dictated user request',
                'reply_via': chat.ADDRESS,
                'dictated': True,
            },
        }, chat.ADDRESS)
        # Even if an unrelated outbound event carries causation=ev_voice['id'] without
        # reply_tracking marking the record handled, conversation_reply_flags must never
        # contradict reply_tracking by tagging a mailbox:* message handled=true.
        service.publish(self.svc, {
            'stream': 'agent.messages',
            'type': 'message.sent',
            'at': 1005.0,
            'causation': ev_voice['id'],
            'payload': {'to': 'peer_agent', 'text': 'Internal side note'},
        }, 'hub_agent')

        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(event_context.conversation_reply_flags(db, 'hub_agent', [ev_voice]), {})
            self.assertEqual(reply_tracking.event_flags(db, 'hub_agent', [ev_voice]), {ev_voice['id']: {'handled': False}})

        folder = self.root / 'identities' / 'hub_agent'
        definition = {
            'id': 'hub_agent', 'station': 'st', 'backend': 'local',
            'event_history': {'max_events': 20, 'trim_events': 10},
        }
        wake = {
            'id': 'wake_voice_1', 'seq': 999, 'stream': 'agent.lifecycle', 'type': 'context.refreshed',
            'publisher': 'hub_agent', 'at': 1010.0, 'payload': {'handoff': 'resume'},
        }
        with mock.patch('cointos.context.knowledge.bootstrap'), \
             mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt_before = event_context.packet(
                folder, definition, [ev_voice], wake,
                delivered_ids={ev_voice['id']}, flag_identity='hub_agent', job_root=self.root,
            )
            self.assertIn('handled=false] User (via voice transcription):', pkt_before['context']['history'][0]['content'])

            with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
                res = await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev_voice['id']],
                    'text': 'Answered voice request',
                })
                self.assertEqual(res['handled'], [ev_voice['id']])

            pkt_after = event_context.packet(
                folder, definition, [ev_voice], wake,
                delivered_ids={ev_voice['id']}, flag_identity='hub_agent', job_root=self.root,
            )
            self.assertIn('handled=true] User (via voice transcription):', pkt_after['context']['history'][0]['content'])
            self.assertEqual(reply_tracking.check_unhandled(self.svc, service.publish, now=5000.0), [])

    async def test_resolved_escalation_not_represented_as_actionable_after_context_refresh(self):
        ev1 = service.publish(self.svc, {
            'stream': 'agent.messages',
            'type': 'message.sent',
            'at': 1000.0,
            'id': 'hub-voice-esc-1',
            'payload': {
                'to': 'hub_agent',
                'text': 'First voice message',
                'reply_via': chat.ADDRESS,
                'dictated': True,
            },
        }, chat.ADDRESS)
        ev2 = service.publish(self.svc, {
            'stream': 'agent.messages',
            'type': 'message.sent',
            'at': 1001.0,
            'id': 'hub-voice-esc-2',
            'payload': {
                'to': 'hub_agent',
                'text': 'Second voice message',
                'reply_via': chat.ADDRESS,
                'dictated': True,
            },
        }, chat.ADDRESS)

        emitted = reply_tracking.check_unhandled(self.svc, service.publish, now=1305.0)
        self.assertEqual(len(emitted), 1)
        esc = emitted[0]

        folder = self.root / 'identities' / 'hub_agent'
        definition = {
            'id': 'hub_agent', 'station': 'st', 'backend': 'local',
            'event_history': {'max_events': 20, 'trim_events': 10},
        }
        wake = {
            'id': 'wake_refresh_1', 'seq': 9999, 'stream': 'agent.lifecycle', 'type': 'context.refreshed',
            'publisher': 'hub_agent', 'at': 1400.0,
            'payload': {'handoff': 'All user messages handled as of this refresh'},
        }

        with mock.patch('cointos.context.knowledge.bootstrap'), \
             mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            # While both messages are still unhandled, the escalation remains visible and actionable.
            pkt_unhandled = event_context.packet(
                folder, definition, [ev1, ev2, esc], wake,
                delivered_ids={ev1['id'], ev2['id'], esc['id']}, flag_identity='hub_agent', job_root=self.root,
            )
            hist_unhandled = [m['content'] for m in pkt_unhandled['context']['history']]
            self.assertTrue(any('handled=false]' in h and 'Unhandled user message(s)' in h for h in hist_unhandled))

            # Partially handling only ev1 leaves the escalation unresolved.
            with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
                r1 = await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev1['id']],
                    'text': 'Handled first message',
                })
            with contextlib.closing(dbs.reader(self.root)) as db:
                self.assertFalse(reply_tracking.escalation_resolved(db, 'hub_agent', esc))
                reply_ev1 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (r1['sent'],)).fetchone())
            pkt_partial = event_context.packet(
                folder, definition, [ev1, ev2, esc, reply_ev1], wake,
                delivered_ids={ev1['id'], ev2['id'], esc['id'], reply_ev1['id']},
                flag_identity='hub_agent', job_root=self.root,
            )
            hist_partial = [m['content'] for m in pkt_partial['context']['history']]
            self.assertTrue(any('handled=false]' in h and 'Unhandled user message(s)' in h for h in hist_partial))

            # Handling ev2 resolves all messages referenced by the escalation.
            with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
                r2 = await service.tool(self.svc, self.actor, 'reply', {
                    'message_ids': [ev2['id']],
                    'text': 'Handled second message',
                })
            with contextlib.closing(dbs.reader(self.root)) as db:
                self.assertTrue(reply_tracking.escalation_resolved(db, 'hub_agent', esc))
                self.assertEqual(reply_tracking.event_flags(db, 'hub_agent', [esc]), {esc['id']: {'handled': True}})
                reply_ev2 = dbs.event(db.execute('SELECT * FROM events WHERE id=?', (r2['sent'],)).fetchone())

            # Refreshed context carries both inbound messages (handled=true) and outbound replies,
            # while filtering out the resolved escalation so it is never re-presented as actionable.
            pkt_refreshed = event_context.packet(
                folder, definition, [ev1, ev2, esc, reply_ev1, reply_ev2], wake,
                delivered_ids={ev1['id'], ev2['id'], esc['id'], reply_ev1['id'], reply_ev2['id']},
                flag_identity='hub_agent', job_root=self.root,
            )
            hist_refreshed = [m['content'] for m in pkt_refreshed['context']['history']]
            self.assertTrue(any(f'Delivered to user (in reply to {ev1["id"]})' in h for h in hist_refreshed))
            self.assertTrue(any(f'Delivered to user (in reply to {ev2["id"]})' in h for h in hist_refreshed))
            self.assertFalse(any('Unhandled user message(s) exceeded the reply timeout' in h for h in hist_refreshed))
            self.assertFalse(any('call reply(message_ids=' in h for h in hist_refreshed))

            # Defense in depth: even direct brief() rendering of a resolved escalation is non-actionable.
            rendered = event_context.brief(esc, folder / 'events' / (esc['id'] + '.json'), flags={'handled': True})
            self.assertIn('handled=true]', rendered)
            self.assertIn('Resolved unhandled-message escalation', rendered)
            self.assertNotIn('call reply(', rendered)

    async def test_already_handled_escalation_suppressed_at_delivery_time(self):
        with dbs.transaction(self.root) as db:
            chat.ensure_mailbox(db)
        ev = self._publish_hub('Race condition message', at=1000.0, op_id='hub-race-1')
        emitted = reply_tracking.check_unhandled(self.svc, service.publish, now=1305.0)
        self.assertEqual(len(emitted), 1)
        esc = emitted[0]
        with contextlib.closing(dbs.reader(self.root)) as db:
            esc_row = dict(db.execute('SELECT * FROM deliveries WHERE event=?', (esc['id'],)).fetchone())

        # In-flight reply lands before the escalation delivery is admitted.
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [ev['id']],
                'text': 'In-flight reply landed',
            })

        folder = self.root / 'identities' / 'hub_agent'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'agent.json').write_text(json.dumps({}))
        posted = []

        async def fake_runtime(_svc, path, body=None):
            if path.endswith('/status'):
                return {
                    'revision': 1, 'phase': 'idle', 'requests': [],
                    'instance': {'id': 'exec_hub_1', 'state': 'idle', 'awaiting_event': False},
                }
            if path.endswith('/inputs') and body is not None:
                posted.append(body)
                return {'request': {'id': body['id']}}
            return {}

        with mock.patch.object(service, 'runtime', side_effect=fake_runtime), \
             mock.patch.object(event_context, 'configuration', return_value=({'instructions': 'inst'}, 'inst')):
            await service.deliver(self.svc, esc_row)

        self.assertEqual(posted, [])
        with contextlib.closing(dbs.reader(self.root)) as db:
            saved = db.execute('SELECT status,error FROM deliveries WHERE id=?', (esc_row['id'],)).fetchone()
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['error'], 'escalation already resolved')

    async def test_mid_delivery_reply_suppresses_escalation_before_admission(self):
        with dbs.transaction(self.root) as db:
            chat.ensure_mailbox(db)
        ev = self._publish_hub('Mid-delivery race message', at=1000.0, op_id='hub-race-2')
        emitted = reply_tracking.check_unhandled(self.svc, service.publish, now=1305.0)
        self.assertEqual(len(emitted), 1)
        esc = emitted[0]
        with contextlib.closing(dbs.reader(self.root)) as db:
            esc_row = dict(db.execute('SELECT * FROM deliveries WHERE event=?', (esc['id'],)).fetchone())

        folder = self.root / 'identities' / 'hub_agent'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'agent.json').write_text(json.dumps({}))
        posted = []

        async def racing_runtime(_svc, path, body=None):
            if path.endswith('/status'):
                # Simulate the in-flight reply landing after projection and before admitting.
                with dbs.transaction(self.root) as db:
                    reply_tracking.mark_handled(db, 'hub_agent', [ev['id']], now=1306.0)
                return {
                    'revision': 1, 'phase': 'idle', 'requests': [],
                    'instance': {'id': 'exec_hub_1', 'state': 'idle', 'awaiting_event': False},
                }
            if path.endswith('/inputs') and body is not None:
                posted.append(body)
                return {'request': {'id': body['id']}}
            return {}

        with mock.patch.object(service, 'runtime', side_effect=racing_runtime), \
             mock.patch.object(event_context, 'configuration', return_value=({'instructions': 'inst'}, 'inst')):
            await service.deliver(self.svc, esc_row)

        self.assertEqual(posted, [])
        with contextlib.closing(dbs.reader(self.root)) as db:
            saved = db.execute('SELECT status,error FROM deliveries WHERE id=?', (esc_row['id'],)).fetchone()
        self.assertEqual(saved['status'], 'cancelled')
        self.assertEqual(saved['error'], 'escalation already resolved')


if __name__ == '__main__':
    unittest.main()
