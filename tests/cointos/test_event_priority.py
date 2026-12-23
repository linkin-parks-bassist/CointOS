"""Tests for event priority levels and delivery classification."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cointos import event_priority, storage as dbs
from cointos.service import publish_tx


def _telegram_event(route='bound', publisher='source:telegram', payload=None):
    return {
        'stream': 'telegram.cointelamateur.inbox', 'type': 'telegram.message',
        'publisher': publisher, 'payload': payload if payload is not None else {
            'route': route, 'message': {'message_id': 1, 'text': 'hi'}},
    }


class EventPriorityPolicyTests(unittest.TestCase):
    def test_user_messages_default_to_critical_and_agent_messages_are_normal(self):
        config = {}
        self.assertEqual(event_priority.for_event(_telegram_event(), config), 'critical')
        self.assertEqual(event_priority.for_event({'stream': 'agent.messages', 'type': 'message.sent',
                                                    'publisher': 'alice', 'payload': {}}, config), 'normal')
        self.assertEqual(event_priority.for_event({'stream': 'agent.messages', 'type': 'message.sent',
                                                    'publisher': 'dashboard', 'payload': {}}, config), 'critical')
        self.assertEqual(event_priority.for_event({'stream': 'agent.messages', 'type': 'message.sent',
                                                    'publisher': 'mailbox:dashboard-chat', 'payload': {}}, config), 'critical')
        # A non-bound Telegram route is not an operator delivery.
        self.assertEqual(event_priority.for_event(_telegram_event(route='unbound'), config), 'normal')

    def test_explicit_and_configured_levels(self):
        config = {'event_priorities': {
            'user': 'high',
            'default': 'normal',
            'streams': {'agent.jobs': 'high'},
            'types': {'ephemera.completed': 'high'},
            'publishers': {'system': 'high'},
        }}
        self.assertEqual(event_priority.for_event(_telegram_event(), config), 'high')
        self.assertEqual(event_priority.for_event({'stream': 'agent.jobs', 'type': 'job.started',
                                                    'publisher': 'runtime', 'payload': {}}, config), 'high')
        self.assertEqual(event_priority.for_event({'stream': 'agent.jobs', 'type': 'ephemera.completed',
                                                    'publisher': 'runtime', 'payload': {}}, config), 'high')
        self.assertEqual(event_priority.for_event(
            _telegram_event(), config, explicit='normal'), 'normal')
        self.assertEqual(event_priority.for_event(
            _telegram_event(), {}, explicit=' CRITICAL '), 'critical')
        self.assertIsNone(event_priority.normalize('urgent'))

    def test_validation_rejects_unknown_levels_and_keys(self):
        self.assertIsNone(event_priority.validate({}))
        self.assertEqual(event_priority.validate({'event_priorities': {'user': 'critical'}}), {'user': 'critical'})
        for bad in (
            {'event_priorities': {'bogus': 'critical'}},
            {'event_priorities': {'user': 'urgent'}},
            {'event_priorities': {'streams': {'agent.messages': 'loud'}}},
            {'event_priorities': {'streams': []}},
        ):
            with self.assertRaises(ValueError):
                event_priority.validate(bad)

    def test_publish_tx_records_explicit_priority_and_rejects_changed_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'agent.messages', {'id': 'agent.messages', 'recipient_field': 'payload.to'})
                dbs.put(db, 'streams', 'events.test', {'id': 'events.test'})
                first = publish_tx(db, 'events.test', 'message.sent', {'text': 'hello'}, 'tester', 'op-1',
                                   priority='CRITICAL')
                stored = dbs.get(db, 'event_labels', first['id'])
                self.assertEqual(stored.get('priority'), 'critical')
                replay = publish_tx(db, 'events.test', 'message.sent', {'text': 'hello'}, 'tester', 'op-1',
                                    priority='critical')
                self.assertEqual(replay['id'], first['id'])
                with self.assertRaises(ValueError):
                    publish_tx(db, 'events.test', 'message.sent', {'text': 'hello'}, 'tester', 'op-1',
                               priority='normal')


if __name__ == '__main__':
    unittest.main()
