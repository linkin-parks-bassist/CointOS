"""Tests for the reply tool and 10-minute unhandled Telegram message watchdog."""
import contextlib
import tempfile
import unittest
from unittest import mock
from cointos import chat, service, storage as dbs, telegram_replies


class TelegramRepliesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = dbs.initialize(self.temp.name)
        self.svc = {'root': self.root, 'config': {'telegram_reply_timeout_seconds': 600.0}}
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': self.temp.name})
            dbs.put(db, 'identities', 'coin', {
                'id': 'coin', 'instance': 'exec_1', 'state': 'active', 'station': 'st',
                'backend': 'local', 'backend_location': 'local',
                'publish': ['*'], 'definition': {},
            })
            dbs.put(db, 'actors', 'exec_1', {'execution': 'exec_1', 'identity': 'coin', 'ephemeral': False})
            for sid in ('telegram.coin.inbox', 'user.messages', 'agent.messages', 'work.teams.messages'):
                dbs.put(db, 'streams', sid, {'id': sid})
            dbs.put(db, 'subscriptions', 'coin.inbox', {
                'id': 'coin.inbox', 'stream': 'telegram.coin.inbox', 'target': 'coin',
                'equals': {'payload.route': 'bound'},
            })
            dbs.put(db, 'subscriptions', 'messages.coin', {
                'id': 'messages.coin', 'stream': 'agent.messages', 'type': 'message.sent',
                'target': 'coin', 'equals': {'payload.to': 'coin'},
            })
            dbs.put(db, 'subscriptions', 'coin.teams', {
                'id': 'coin.teams', 'stream': 'work.teams.messages', 'target': 'coin',
            })
        self.actor = {'execution': 'exec_1', 'identity': 'coin', 'ephemeral': False}

    async def _fake_runtime(self, _svc, path, _body=None):
        ident = path.split('/')[1] if path.startswith('instances/') else 'exec_1'
        return {'instance': {'id': ident, 'state': 'running'}, 'phase': 'running', 'revision': 1, 'requests': []}

    def _publish_tg(self, message_id, *, at=1000.0, route='bound', kind='telegram.message'):
        return service.publish(self.svc, {
            'stream': 'telegram.coin.inbox',
            'type': kind,
            'at': at,
            'payload': {
                'route': route,
                'message': {'message_id': message_id, 'from': {'id': 7}, 'text': f'hello {message_id}'},
            },
        }, 'source:coin.telegram')

    async def test_send_message_alone_does_not_mark_handled_and_10min_watchdog_fires(self):
        ev = self._publish_tg(142, at=1000.0)
        # Non-Telegram stream is never tracked.
        service.publish(self.svc, {
            'stream': 'work.teams.messages', 'type': 'teams.message.received', 'at': 1000.0,
            'payload': {'text': 'teams ping'},
        }, 'system')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            await service.tool(self.svc, self.actor, 'send_message', {'to': 'user', 'text': 'plain send'})

        # Before 10 minutes: no escalation.
        self.assertEqual(telegram_replies.check_unhandled(self.svc, service.publish, now=1599.0), [])

        # At 10 minutes: escalation fires because send_message does NOT mark Telegram messages handled.
        emitted = telegram_replies.check_unhandled(self.svc, service.publish, now=1600.0)
        self.assertEqual(len(emitted), 1)
        payload = emitted[0]['payload']
        self.assertEqual(payload['to'], 'coin')
        self.assertEqual(payload['kind'], 'telegram.unhandled_messages')
        self.assertEqual(len(payload['unhandled']), 1)
        self.assertEqual(payload['unhandled'][0]['message_id'], 142)
        self.assertEqual(payload['unhandled'][0]['event_id'], ev['id'])
        self.assertEqual(payload['unhandled'][0]['age_seconds'], 600)

        # Does not re-fire before another 10 minutes.
        self.assertEqual(telegram_replies.check_unhandled(self.svc, service.publish, now=2100.0), [])
        # Re-fires after another 10 minutes if still unhandled.
        emitted2 = telegram_replies.check_unhandled(self.svc, service.publish, now=2200.0)
        self.assertEqual(len(emitted2), 1)

    async def test_worker_reply_never_addresses_owner(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'worker', {'id': 'worker', 'state': 'active', 'parent': 'coin'})
        incoming = service.publish(self.svc, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'coin', 'text': 'Progress'},
        }, 'worker')
        body = {'message_ids': [incoming['id']], 'text': 'Continue', 'id': 'worker-reply'}
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            result = await service.tool(self.svc, self.actor, 'reply', body)
            retry = await service.tool(self.svc, self.actor, 'reply', body)
            with self.assertRaisesRegex(ValueError, 'separately'):
                await service.tool(self.svc, self.actor, 'reply', dict(body, message_ids=[incoming['id'], 42]))
        self.assertEqual(result['to'], 'worker')
        self.assertEqual(result['sent'], retry['sent'])
        self.assertEqual(chat.inbox(self.root, 0, 0)['messages'], [])
        self.assertEqual([m['text'] for m in chat.history(self.root, 'coin', 0)], ['Progress'])
        self.assertEqual([m['text'] for m in chat.history(self.root, 'worker', 0)], ['Progress', 'Continue'])
        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertEqual(dbs.events(db, 'user.messages'), [])
            self.assertEqual(dbs.events(db, chat.STREAM), [])
            self.assertEqual(dbs.events(db, 'agent.messages')[-1]['causation'], incoming['id'])

    async def test_dashboard_reply_bypasses_enabled_telegram_outbox(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'subscriptions', 'outbox', {
                'id': 'outbox', 'stream': 'user.messages', 'sink': 'coin.telegram'})
        inbound = service.publish(self.svc, {
            'stream': 'agent.messages', 'type': 'message.sent',
            'payload': {'to': 'coin', 'text': 'Dashboard question'},
        }, chat.ADDRESS)
        body = {'message_ids': [inbound['id']], 'text': 'Hub answer', 'id': 'retry'}
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            result = await service.tool(self.svc, self.actor, 'reply', body)
            retry = await service.tool(self.svc, self.actor, 'reply', body)
        self.assertEqual(result['to'], chat.ADDRESS)
        self.assertEqual(result['sent'], retry['sent'])
        self.assertEqual([m['text'] for m in chat.inbox(self.root, 0, 0)['messages']], ['Hub answer'])
        with contextlib.closing(dbs.reader(self.root)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM deliveries WHERE subscription='outbox'").fetchone())
            self.assertEqual(dbs.events(db, chat.STREAM)[0]['causation'], inbound['id'])

    async def test_reply_sends_user_message_marks_handled_and_dedups(self):
        ev1 = self._publish_tg(201, at=1000.0)
        ev2 = self._publish_tg(202, at=1005.0)

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            res = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [201, ev2['id']],
                'text': 'Both handled!',
            })
            self.assertTrue(res['ok'])
            self.assertEqual(res['handled'], [201, ev2['id']])
            self.assertEqual(res['already_handled'], [])
            self.assertTrue(res['sent'])

            # Dedup: calling reply again on already-handled IDs without text is a clean no-op.
            res2 = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [201, 202]})
            self.assertEqual(res2['handled'], [])
            self.assertEqual(res2['already_handled'], [201, 202])
            self.assertIsNone(res2['sent'])

            # Calling reply again WITH new text on an already-handled ID still delivers the text.
            res3 = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [201],
                'text': 'Follow-up answer!',
            })
            self.assertEqual(res3['handled'], [])
            self.assertEqual(res3['already_handled'], [201])
            self.assertTrue(res3['sent'])
            self.assertNotEqual(res3['sent'], res['sent'])

        # Watchdog stays silent past 10 minutes.
        self.assertEqual(telegram_replies.check_unhandled(self.svc, service.publish, now=5000.0), [])

        # Confirm user.messages received both the initial reply and the follow-up reply text.
        with contextlib.closing(dbs.connect(self.root)) as db:
            user_msgs = [e for e in dbs.events(db) if e['stream'] == 'user.messages']
        self.assertEqual(len(user_msgs), 2)
        self.assertEqual(user_msgs[0]['payload']['text'], 'Both handled!')
        self.assertEqual(user_msgs[0]['payload']['reply_to'], ev1['id'])
        self.assertEqual(user_msgs[1]['payload']['text'], 'Follow-up answer!')
        self.assertEqual(user_msgs[1]['payload']['reply_to'], ev1['id'])

    async def test_reply_with_empty_string_marks_handled_without_sending(self):
        self._publish_tg(250, at=1000.0)
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            res = await service.tool(self.svc, self.actor, 'reply', {
                'message_ids': [250],
                'text': '',
            })
        self.assertTrue(res['ok'])
        self.assertTrue(res['accepted'])
        self.assertEqual(res['handled'], [250])
        self.assertEqual(res['already_handled'], [])
        self.assertIsNone(res['sent'])
        self.assertEqual(telegram_replies.check_unhandled(self.svc, service.publish, now=5000.0), [])
        with contextlib.closing(dbs.connect(self.root)) as db:
            user_msgs = [e for e in dbs.events(db) if e['stream'] == 'user.messages']
        self.assertEqual(user_msgs, [])

    async def test_ephemeral_send_message_to_user_is_refused(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'ephemera', 'job_child_1', {
                'id': 'job_child_1', 'parent': 'coin', 'origin': 'job_child_1',
                'station': 'st', 'state': 'running', 'options': {'agent_tools': ['*']},
            })
            dbs.put(db, 'actors', 'job_child_1', {
                'execution': 'job_child_1', 'identity': 'coin', 'ephemeral': True,
            })
        child_actor = {'execution': 'job_child_1', 'identity': 'coin', 'ephemeral': True}
        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            with self.assertRaisesRegex(ValueError, r'ephemeral jobs cannot send_message to "user".*coin.*complete_job'):
                await service.tool(self.svc, child_actor, 'send_message', {'to': 'user', 'text': 'hello david'})
        with contextlib.closing(dbs.connect(self.root)) as db:
            user_msgs = [e for e in dbs.events(db) if e['stream'] == 'user.messages']
        self.assertEqual(user_msgs, [])

    async def test_paused_or_stopped_identity_is_not_escalated(self):
        self._publish_tg(301, at=1000.0)
        with dbs.transaction(self.root) as db:
            ident = dbs.require(db, 'identities', 'coin')
            ident['state'] = 'stopped'
            dbs.put(db, 'identities', 'coin', ident)
        self.assertEqual(telegram_replies.check_unhandled(self.svc, service.publish, now=2000.0), [])

    async def test_event_flags_render_handled_status_without_suppressing_events(self):
        from cointos import context as event_context

        ev1 = self._publish_tg(401, at=1000.0)
        ev2 = self._publish_tg(402, at=1005.0)
        with dbs.transaction(self.root) as db:
            ev_other = service.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'coin', 'text': 'hello from peer'}, 'peer', 'op-peer-1', at=1010.0,
            )
            flags_before = telegram_replies.event_flags(db, 'coin')
            delivered = {ev1['id'], ev2['id'], ev_other['id']}

        self.assertEqual(flags_before[ev1['id']], {'handled': False})
        self.assertEqual(flags_before[ev2['id']], {'handled': False})
        self.assertNotIn(ev_other['id'], flags_before)

        folder = self.root / 'identities' / 'coin'
        definition = {
            'id': 'coin', 'station': 'st', 'backend': 'local',
            'event_history': {'max_events': 20, 'trim_events': 10},
        }
        wake = {'id': 'wake_1', 'seq': 999, 'stream': 'agent.lifecycle', 'type': 'context.refreshed',
                'publisher': 'coin', 'at': 1020.0, 'payload': {'handoff': 'resume'}}

        with mock.patch('cointos.context.knowledge.bootstrap'), mock.patch('cointos.context.knowledge.startup', return_value='inst'):
            pkt_before = event_context.packet(
                folder, definition, [ev1, ev2, ev_other], wake,
                delivered_ids=delivered, event_flags=flags_before,
            )
            hist_before = [m['content'] for m in pkt_before['context']['history']]
            self.assertEqual(len(hist_before), 3)
            self.assertIn('handled=false] Telegram message received from 7 (telegram message_id 401):', hist_before[0])
            self.assertIn('handled=false] Telegram message received from 7 (telegram message_id 402):', hist_before[1])
            self.assertNotIn('handled=', hist_before[2])

            with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
                await service.tool(self.svc, self.actor, 'reply', {'message_ids': [401], 'text': 'Answered 401'})

            with contextlib.closing(dbs.connect(self.root)) as db:
                flags_after = telegram_replies.event_flags(db, 'coin')
            self.assertEqual(flags_after[ev1['id']], {'handled': True})
            self.assertEqual(flags_after[ev2['id']], {'handled': False})

            pkt_after = event_context.packet(
                folder, definition, [ev1, ev2, ev_other], wake,
                delivered_ids=delivered, event_flags=flags_after,
            )
            hist_after = [m['content'] for m in pkt_after['context']['history']]
            # Handled event is NOT suppressed — all 3 events remain visible with updated flag.
            self.assertEqual(len(hist_after), 3)
            self.assertIn('handled=true] Telegram message received from 7 (telegram message_id 401):', hist_after[0])
            self.assertIn('handled=false] Telegram message received from 7 (telegram message_id 402):', hist_after[1])
            self.assertNotIn('handled=', hist_after[2])

    async def test_mailbox_reply_tool_first_retry_batch_and_send_message_receipts(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'subscriptions', 'messages.coin', {
                'id': 'messages.coin', 'stream': 'agent.messages', 'target': 'coin', 'enabled': True,
            })

        def publish_hub_msg(op_id, text):
            return service.publish(self.svc, {
                'stream': 'agent.messages', 'type': 'message.sent', 'id': op_id,
                'payload': {'to': 'coin', 'text': text, 'reply_via': 'mailbox:dashboard-chat'},
            }, 'mailbox:dashboard-chat')

        e1 = publish_hub_msg('hub-op-1', 'First hub question')
        e2 = publish_hub_msg('hub-op-2', 'Batch hub question A')
        e3 = publish_hub_msg('hub-op-3', 'Batch hub question B')
        e4 = publish_hub_msg('hub-op-4', 'Direct send_message question')

        with mock.patch.object(service, 'runtime', side_effect=self._fake_runtime):
            # 1. First reply() must report e1 in handled (NOT already_handled!)
            r1 = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [e1['id']], 'text': 'Answer 1'})
            self.assertTrue(r1['ok'])
            self.assertEqual(r1['handled'], [e1['id']])
            self.assertEqual(r1['already_handled'], [])

            # 2. Retry / second reply() on e1 reports already_handled=[e1]
            r1_again = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [e1['id']], 'text': 'Follow-up 1'})
            self.assertEqual(r1_again['handled'], [])
            self.assertEqual(r1_again['already_handled'], [e1['id']])

            # 3. Batch reply() on [e2, e3] marks both handled in one call
            r_batch = await service.tool(self.svc, self.actor, 'reply', {'message_ids': [e2['id'], e3['id']], 'text': 'Batch answer'})
            self.assertEqual(r_batch['handled'], [e2['id'], e3['id']])
            self.assertEqual(r_batch['already_handled'], [])

            # 4. Standalone send_message(..., reply_to=e4) also marks e4 handled
            await service.tool(self.svc, self.actor, 'send_message', {
                'to': 'mailbox:dashboard-chat', 'text': 'Direct reply', 'reply_to': e4['id'],
            })
            with contextlib.closing(dbs.connect(self.root)) as db:
                flags = telegram_replies.event_flags(db, 'coin', [e1, e2, e3, e4])
            for ev in (e1, e2, e3, e4):
                self.assertEqual(flags[ev['id']], {'handled': True})


if __name__ == '__main__':
    unittest.main()
