"""At-least-once outbound transport recovery and receipt idempotency tests."""
import tempfile
import unittest
from unittest.mock import patch

from cointos import service as svc, storage as dbs, transports


class GeneratedAdapter:
    def __init__(self, plans=None, outcomes=None):
        self.plans = list(plans) if plans is not None else []
        self.outcomes = list(outcomes) if outcomes is not None else []
        self.calls = []

    def plan(self, sink, event):
        if self.plans:
            planned = self.plans.pop(0)
            return planned(sink, event) if callable(planned) else planned
        return [{'method': 'sendMessage', 'parameters': {'chat_id': sink.get('chat_id', 1), 'text': event['payload']['text']}}]

    def execute(self, sink, operation):
        self.calls.append(operation)
        if not self.outcomes:
            return {'ok': True, 'result': {'message_id': len(self.calls)}}
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _setup_root(root, receipt_stream=None):
    with dbs.transaction(root) as db:
        dbs.put(db, 'streams', 'outbound', {'id': 'outbound'})
        if receipt_stream:
            dbs.put(db, 'streams', receipt_stream, {'id': receipt_stream})
        sink = {'id': 'out', 'module': 'generated.adapter', 'chat_id': 1}
        if receipt_stream:
            sink['receipt_stream'] = receipt_stream
        dbs.put(db, 'sinks', 'out', sink)
        dbs.put(db, 'subscriptions', 'sub-out', {'id': 'sub-out', 'stream': 'outbound', 'sink': 'out'})
        event = svc.publish_tx(db, 'outbound', 'message.sent', {'text': 'hello'}, 'actor-a', 'op-1')
        delivery = dict(db.execute('SELECT * FROM deliveries WHERE subscription=?', ('sub-out',)).fetchone())
    return event, delivery


class TransportRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_completion_replay_skips_adapter_and_converges_delivery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root, receipt_stream='receipts')
            with dbs.transaction(root) as db:
                sink=dbs.require(db,'sinks','out')
                sink['receipt_type']='telegram.message.delivered'
                dbs.put(db,'sinks','out',sink)
                dbs.put(db,'subscriptions','sent-copy',{'id':'sent-copy','stream':'receipts',
                    'type':'telegram.message.delivered','target':'actor-a','delivery_mode':'inject'})
            adapter = GeneratedAdapter(outcomes=[{'ok': True, 'result': {'message_id': 101}}])
            sub = {'id': 'sub-out', 'sink': 'out'}

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                self.assertEqual(len(adapter.calls), 1)

                # Simulate lost ACK before delivery status converged to accepted.
                with dbs.transaction(root) as db:
                    db.execute("UPDATE deliveries SET status='sending', error='crash before ack' WHERE id=?", (delivery['id'],))

                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

            self.assertEqual(len(adapter.calls), 1)
            with dbs.connect(root) as db:
                row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                effect = dbs.get(db, 'effects', dbs.digest([delivery['id'], 0]))
                receipts = dbs.events(db, stream='receipts')
                copies=db.execute('SELECT count(*) FROM deliveries WHERE subscription=?',('sent-copy',)).fetchone()[0]
            self.assertEqual(row['status'], 'accepted')
            self.assertIsNone(row['error'])
            self.assertEqual(effect['state'], 'accepted')
            self.assertEqual(effect['attempts'], 1)
            self.assertIsNone(effect['error'])
            self.assertEqual(len(receipts), 1)
            self.assertEqual(copies, 1)

    async def test_multi_operation_replay_skips_completed_and_retries_uncertain(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root, receipt_stream='receipts')
            ops = [
                {'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'chunk-1'}},
                {'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'chunk-2'}},
            ]
            adapter = GeneratedAdapter(
                plans=[ops, ops],
                outcomes=[
                    {'ok': True, 'result': {'message_id': 1}},
                    {'ok': False, 'error': 'gateway timeout', 'error_code': 504},
                    {'ok': True, 'result': {'message_id': 2}},
                ],
            )
            sub = {'id': 'sub-out', 'sink': 'out'}

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                with dbs.connect(root) as db:
                    self.assertEqual(db.execute('SELECT status FROM deliveries WHERE id=?', (delivery['id'],)).fetchone()[0], 'uncertain')
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

            self.assertEqual([call['parameters']['text'] for call in adapter.calls], ['chunk-1', 'chunk-2', 'chunk-2'])
            with dbs.connect(root) as db:
                row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                eff0 = dbs.get(db, 'effects', dbs.digest([delivery['id'], 0]))
                eff1 = dbs.get(db, 'effects', dbs.digest([delivery['id'], 1]))
                receipts = dbs.events(db, stream='receipts')
            self.assertEqual(row['status'], 'accepted')
            self.assertEqual(eff0['attempts'], 1)
            self.assertEqual(eff1['attempts'], 2)
            self.assertIsNone(eff1['error'])
            self.assertEqual(len(receipts), 2)

    async def test_changed_operation_body_conflicts_on_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root)
            op_original = [{'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'original'}}]
            op_changed = [{'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'mutated'}}]
            adapter = GeneratedAdapter(
                plans=[op_original, op_changed],
                outcomes=[{'ok': False, 'error': 'temporary outage'}],
            )
            sub = {'id': 'sub-out', 'sink': 'out'}
            key = dbs.digest([delivery['id'], 0])

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                with dbs.connect(root) as db:
                    before = dbs.get(db, 'effects', key)
                with self.assertRaisesRegex(ValueError, 'outbound operation changed during replay'):
                    await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

            self.assertEqual(len(adapter.calls), 1)
            with dbs.connect(root) as db:
                after = dbs.get(db, 'effects', key)
            self.assertEqual(after, before)

    async def test_uncertain_sending_and_pending_prior_effects_retry_automatically(self):
        for prior_state, expected_attempts in (('uncertain', 2), ('sending', 2), ('pending', 1)):
            with self.subTest(prior_state=prior_state), tempfile.TemporaryDirectory() as temporary:
                root = dbs.initialize(temporary)
                event, delivery = _setup_root(root, receipt_stream='receipts')
                op = {'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'hello'}}
                key = dbs.digest([delivery['id'], 0])
                fp = dbs.digest(op)

                # Seed prior effect without new metadata fields to verify legacy compatibility too.
                with dbs.transaction(root) as db:
                    dbs.put(db, 'effects', key, {
                        'id': key,
                        'operation': op,
                        'state': prior_state,
                        'receipt': {'ok': False, 'error': 'prior unknown outcome'},
                    })
                    db.execute('UPDATE deliveries SET status=? WHERE id=?', (prior_state, delivery['id']))

                adapter = GeneratedAdapter(outcomes=[{'ok': True, 'result': {'message_id': 77}}])
                sub = {'id': 'sub-out', 'sink': 'out'}
                with patch.object(transports.importlib, 'import_module', return_value=adapter):
                    await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

                self.assertEqual(len(adapter.calls), 1)
                with dbs.connect(root) as db:
                    row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                    effect = dbs.get(db, 'effects', key)
                    receipts = dbs.events(db, stream='receipts')
                self.assertEqual(row['status'], 'accepted')
                self.assertIsNone(row['error'])
                self.assertEqual(effect['id'], key)
                self.assertEqual(effect['fingerprint'], fp)
                self.assertEqual(effect['state'], 'accepted')
                self.assertEqual(effect['attempts'], expected_attempts)
                self.assertIsNone(effect['error'])
                self.assertEqual(len(receipts), 1)

    async def test_send_error_before_send_and_transient_429_retry_with_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root)
            adapter = GeneratedAdapter(outcomes=[
                ConnectionError('dns lookup failed'),
                {'ok': False, 'error_code': 429, 'error': 'Too Many Requests'},
                {'ok': True, 'result': {'message_id': 9}},
            ])
            sub = {'id': 'sub-out', 'sink': 'out'}
            key = dbs.digest([delivery['id'], 0])

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                # Attempt 1: exception before send
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                with dbs.connect(root) as db:
                    eff1 = dbs.get(db, 'effects', key)
                    deliv1 = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                self.assertEqual(eff1['state'], 'uncertain')
                self.assertEqual(eff1['attempts'], 1)
                self.assertIn('dns lookup failed', eff1['error'])
                self.assertEqual(deliv1['status'], 'uncertain')
                self.assertIn('dns lookup failed', deliv1['error'])

                # Attempt 2: HTTP 429 rate limit remains retryable (uncertain)
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                with dbs.connect(root) as db:
                    eff2 = dbs.get(db, 'effects', key)
                    deliv2 = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                self.assertEqual(eff2['id'], eff1['id'])
                self.assertEqual(eff2['fingerprint'], eff1['fingerprint'])
                self.assertEqual(eff2['state'], 'uncertain')
                self.assertEqual(eff2['attempts'], 2)
                self.assertEqual(eff2['error'], 'Too Many Requests')
                self.assertEqual(deliv2['status'], 'uncertain')

                # Attempt 3: succeeds
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                with dbs.connect(root) as db:
                    eff3 = dbs.get(db, 'effects', key)
                    deliv3 = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                self.assertEqual(eff3['id'], eff1['id'])
                self.assertEqual(eff3['fingerprint'], eff1['fingerprint'])
                self.assertEqual(eff3['state'], 'accepted')
                self.assertEqual(eff3['attempts'], 3)
                self.assertIsNone(eff3['error'])
                self.assertEqual(deliv3['status'], 'accepted')
                self.assertIsNone(deliv3['error'])
            self.assertEqual(len(adapter.calls), 3)

    async def test_4xx_refusal_retries_and_recovers_without_manual_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root)
            adapter = GeneratedAdapter(outcomes=[
                {'ok': False, 'error_code': 400, 'error': 'Bad Request: chat not found'},
            ])
            sub = {'id': 'sub-out', 'sink': 'out'}
            key = dbs.digest([delivery['id'], 0])

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

            self.assertEqual(len(adapter.calls), 2)
            with dbs.connect(root) as db:
                row = dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery['id'],)).fetchone())
                effect = dbs.get(db, 'effects', key)
            self.assertEqual(row['status'], 'accepted')
            self.assertIsNone(row['error'])
            self.assertEqual(effect['state'], 'accepted')
            self.assertEqual(effect['attempts'], 2)

    async def test_publication_lost_ack_idempotency(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'outbound', {'id': 'outbound'})
                dbs.put(db, 'streams', 'receipts', {'id': 'receipts'})
                dbs.put(db, 'sinks', 'out', {'id': 'out', 'module': 'generated.adapter', 'chat_id': 1, 'receipt_stream': 'receipts'})
                dbs.put(db, 'subscriptions', 'sub-out', {'id': 'sub-out', 'stream': 'outbound', 'sink': 'out'})

                first = svc.publish_tx(db, 'outbound', 'message.sent', {'text': 'idempotent'}, 'actor-a', 'pub-op-1')
                # Simulate lost ACK on publication: retry with same operation ID and payload.
                second = svc.publish_tx(db, 'outbound', 'message.sent', {'text': 'idempotent'}, 'actor-a', 'pub-op-1')
                self.assertEqual(first, second)
                self.assertEqual(len(dbs.events(db, stream='outbound')), 1)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0], 1)

                # Same operation ID with different body must raise conflict.
                with self.assertRaisesRegex(ValueError, 'publication ID reused with different content'):
                    svc.publish_tx(db, 'outbound', 'message.sent', {'text': 'different'}, 'actor-a', 'pub-op-1')

                delivery = dict(db.execute('SELECT * FROM deliveries WHERE subscription=?', ('sub-out',)).fetchone())

            # Deliver and verify receipt publication with 'receipt:' + key is also idempotent on lost ACK.
            receipt_result = {'ok': True, 'result': {'message_id': 55}}
            adapter = GeneratedAdapter(outcomes=[receipt_result])
            sub = {'id': 'sub-out', 'sink': 'out'}
            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, first, svc.publish_tx)

            key = dbs.digest([delivery['id'], 0])
            op = {'method': 'sendMessage', 'parameters': {'chat_id': 1, 'text': 'idempotent'}}
            with dbs.transaction(root) as db:
                existing_receipt = dbs.events(db, stream='receipts')[0]
                replayed_receipt = svc.publish_tx(
                    db, 'receipts', 'delivery.accepted',
                    {'sender': first['publisher'], 'source_event': first['id'], 'operation': op,
                     'attempts': 1, 'receipt': receipt_result, 'text': 'idempotent'},
                    'sink:out', 'receipt:' + key, first['id'],
                )
                self.assertEqual(replayed_receipt, existing_receipt)
                self.assertEqual(len(dbs.events(db, stream='receipts')), 1)

    async def test_receipt_and_effect_expose_retry_attempts_for_duplicate_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root, receipt_stream='receipts')
            adapter = GeneratedAdapter(outcomes=[
                {'ok': False, 'error': 'Telegram transport failed; acceptance is unknown. Inspect before repeating an effect.'},
                {'ok': True, 'result': {'message_id': 1695}},
            ])
            sub = {'id': 'sub-out', 'sink': 'out'}
            key = dbs.digest([delivery['id'], 0])

            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)
                await transports.deliver({'root': root}, delivery, sub, event, svc.publish_tx)

            with dbs.connect(root) as db:
                effect = dbs.get(db, 'effects', key)
                receipts = dbs.events(db, stream='receipts')
            self.assertEqual(effect['attempts'], 2)
            self.assertIsNone(effect['error'])
            self.assertEqual([item['error'] for item in effect['attempt_errors']],
                             ['Telegram transport failed; acceptance is unknown. Inspect before repeating an effect.'])
            self.assertEqual(len(receipts), 1)
            payload = receipts[0]['payload']
            self.assertEqual(payload['attempts'], 2)
            self.assertEqual(payload['attempt_errors'], effect['attempt_errors'])
            self.assertEqual(payload['receipt']['result']['message_id'], 1695)

    async def test_first_try_receipt_reports_single_attempt_without_error_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = dbs.initialize(temporary)
            event, delivery = _setup_root(root, receipt_stream='receipts')
            adapter = GeneratedAdapter(outcomes=[{'ok': True, 'result': {'message_id': 42}}])
            with patch.object(transports.importlib, 'import_module', return_value=adapter):
                await transports.deliver({'root': root}, delivery, {'id': 'sub-out', 'sink': 'out'},
                                         event, svc.publish_tx)
            with dbs.connect(root) as db:
                receipts = dbs.events(db, stream='receipts')
            self.assertEqual(len(receipts), 1)
            self.assertEqual(receipts[0]['payload']['attempts'], 1)
            self.assertNotIn('attempt_errors', receipts[0]['payload'])


if __name__ == '__main__':
    unittest.main()
