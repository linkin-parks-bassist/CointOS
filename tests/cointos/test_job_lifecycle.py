import tempfile
import unittest

from cointos import job_lifecycle, storage


class StubPublisher:
    """In-memory + disposable SQLite stub publisher matching publish_tx signature."""

    def __init__(self, durable=False):
        self.calls = []
        self.durable = durable
        self._by_operation = {}

    def __call__(self, db, stream, kind, payload, publisher, operation):
        storage.require(db, 'streams', stream)
        record = {
            'stream': stream,
            'type': kind,
            'payload': payload,
            'publisher': publisher,
            'operation': operation,
        }
        fingerprint = storage.digest({
            'stream': stream,
            'type': kind,
            'payload': payload,
            'publisher': publisher,
        })
        if operation in self._by_operation:
            prior_fp, prior_event = self._by_operation[operation]
            if prior_fp != fingerprint:
                raise ValueError('publication ID reused with different content')
            return prior_event
        self.calls.append(record)
        event = {
            'id': storage.identifier('evt'),
            'stream': stream,
            'type': kind,
            'payload': payload,
            'publisher': publisher,
            'operation': operation,
        }
        if self.durable:
            db.execute(
                'INSERT INTO events(id,stream,type,payload,publisher,at,causation,operation,fingerprint) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (event['id'], stream, kind, storage.canonical(payload), publisher, 1.0, None, operation, fingerprint),
            )
            for sub in storage.objects(db, 'subscriptions'):
                if sub.get('enabled', True) and sub['stream'] == stream:
                    delivery = storage.digest([sub['id'], event['id']])
                    db.execute(
                        'INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,?,?,?)',
                        (delivery, event['id'], sub['target'], sub['id'], 'pending', None, None),
                    )
        self._by_operation[operation] = (fingerprint, event)
        return event


class JobLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ensure_creates_origin_stream_and_ordinary_parent_subscription(self):
        job = {'id': 'job_origin_1', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            stream = job_lifecycle.ensure(db, job)
            self.assertEqual(stream, 'agent.lifecycle.job_origin_1')
            self.assertEqual(storage.get(db, 'streams', 'agent.lifecycle.job_origin_1'),
                             {'id': 'agent.lifecycle.job_origin_1'})
            sub = storage.get(db, 'subscriptions', 'job.lifecycle.job_origin_1')
            self.assertEqual(sub, {
                'id': 'job.lifecycle.job_origin_1',
                'stream': 'agent.lifecycle.job_origin_1',
                'target': 'planner',
            })
            # Ordinary input path: no special action, sink, condition, or execution override.
            self.assertNotIn('action', sub)
            self.assertNotIn('sink', sub)
            self.assertNotIn('execution', sub)
            self.assertNotIn('condition', sub)
            self.assertTrue(job['lifecycle_channel_initialized'])
            self.assertTrue(storage.require(db, 'ephemera', 'job_origin_1')['lifecycle_channel_initialized'])
            # Legacy shared agent.jobs path is untouched.
            self.assertIsNone(storage.get(db, 'streams', 'agent.jobs'))
            self.assertIsNone(storage.get(db, 'subscriptions', 'jobs.planner'))
            self.assertEqual(storage.events(db), [])

    def test_ensure_respects_notify_parent_false(self):
        job = {'id': 'job_quiet', 'parent': 'planner', 'notify_parent': False, 'state': 'running'}
        successor = {'id': 'job_quiet_2', 'origin': 'job_quiet', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            stream = job_lifecycle.ensure(db, job)
            self.assertEqual(stream, 'agent.lifecycle.job_quiet')
            self.assertIsNotNone(storage.get(db, 'streams', 'agent.lifecycle.job_quiet'))
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_quiet'))
            self.assertTrue(job['lifecycle_channel_initialized'])

            # Successor inherits initialized state and does not create a parent subscription.
            self.assertEqual(job_lifecycle.ensure(db, successor), 'agent.lifecycle.job_quiet')
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_quiet'))
            self.assertTrue(successor['lifecycle_channel_initialized'])

    def test_deleted_subscription_not_recreated_after_init_or_on_successor(self):
        stub = StubPublisher()
        job_1 = {'id': 'job_1', 'origin': 'job_1', 'parent': 'planner', 'state': 'running'}
        job_2 = {'id': 'job_2', 'origin': 'job_1', 'parent': 'planner', 'previous': 'job_1', 'state': 'running'}
        with storage.transaction(self.root) as db:
            job_lifecycle.ensure(db, job_1)
            self.assertIsNotNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_1'))

            # Delete the subscription after initialization.
            db.execute("DELETE FROM objects WHERE kind='subscriptions' AND id=?", ('job.lifecycle.job_1',))
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_1'))

            # Re-ensuring the same job or a stale copy must not recreate the subscription.
            job_lifecycle.ensure(db, job_1)
            stale_copy = {'id': 'job_1', 'origin': 'job_1', 'parent': 'planner', 'state': 'running'}
            job_lifecycle.ensure(db, stale_copy)
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_1'))

            # Publishing still succeeds on the origin stream without recreating the subscription.
            job_lifecycle.publish(db, job_1, 'exhausted', stub, {'reason': 'context_limit'})
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_1'))

            # Exhaustion successor shares origin stream and must not recreate the deleted subscription.
            job_lifecycle.publish(db, job_2, 'started', stub, {'previous': 'job_1'})
            self.assertIsNone(storage.get(db, 'subscriptions', 'job.lifecycle.job_1'))
            self.assertTrue(job_2['lifecycle_channel_initialized'])
            self.assertEqual([call['stream'] for call in stub.calls],
                             ['agent.lifecycle.job_1', 'agent.lifecycle.job_1'])

    def test_ensure_preserves_existing_stream_and_subscription_policy(self):
        job = {'id': 'job_policy', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            job_lifecycle.ensure(db, job)
            storage.put(db, 'streams', 'agent.lifecycle.job_policy',
                        {'id': 'agent.lifecycle.job_policy', 'delivery_mode': 'queue'})
            storage.put(db, 'subscriptions', 'job.lifecycle.job_policy',
                        {'id': 'job.lifecycle.job_policy', 'stream': 'agent.lifecycle.job_policy',
                         'target': 'planner', 'enabled': False, 'delivery_mode': 'queue'})

            job_lifecycle.ensure(db, job)
            self.assertEqual(storage.get(db, 'streams', 'agent.lifecycle.job_policy')['delivery_mode'], 'queue')
            sub = storage.get(db, 'subscriptions', 'job.lifecycle.job_policy')
            self.assertFalse(sub['enabled'])
            self.assertEqual(sub['delivery_mode'], 'queue')

    def test_exhaustion_successors_share_origin_stream_with_deterministic_operations(self):
        stub = StubPublisher()
        job_1 = {'id': 'exec_1', 'origin': 'exec_1', 'parent': 'planner', 'state': 'running'}
        job_2 = {'id': 'exec_2', 'origin': 'exec_1', 'parent': 'planner', 'previous': 'exec_1', 'state': 'running'}
        job_3 = {'id': 'exec_3', 'origin': 'exec_1', 'parent': 'planner', 'previous': 'exec_2', 'state': 'running'}

        with storage.transaction(self.root) as db:
            first = job_lifecycle.publish(db, job_1, 'started', stub)
            second = job_lifecycle.publish(db, job_1, 'exhausted', stub, {'seq': 1})
            third = job_lifecycle.publish(db, job_2, 'started', stub, {'previous': 'exec_1'})
            fourth = job_lifecycle.publish(db, job_2, 'exhausted', stub, {'seq': 2})
            # Retrying the same execution+kind is deterministic and idempotent.
            fourth_retry = job_lifecycle.publish(db, job_2, 'exhausted', stub, {'seq': 2})
            fifth = job_lifecycle.publish(db, job_3, 'started', stub, {'previous': 'exec_2'})
            sixth = job_lifecycle.publish(db, job_3, 'complete', stub, {'request_state': 'complete'})

            self.assertEqual(fourth, fourth_retry)
            self.assertEqual(len(stub.calls), 6)
            self.assertEqual({call['stream'] for call in stub.calls}, {'agent.lifecycle.exec_1'})
            self.assertEqual([call['publisher'] for call in stub.calls], ['runtime'] * 6)
            self.assertEqual([call['payload']['job'] for call in stub.calls], ['exec_1'] * 6)
            self.assertEqual([call['payload']['parent'] for call in stub.calls], ['planner'] * 6)
            self.assertEqual(
                [call['payload']['execution'] for call in stub.calls],
                ['exec_1', 'exec_1', 'exec_2', 'exec_2', 'exec_3', 'exec_3'],
            )
            operations = [call['operation'] for call in stub.calls]
            self.assertEqual(len(set(operations)), 6)
            self.assertEqual(first['operation'], job_lifecycle.operation_id('exec_1', 'started'))
            self.assertEqual(second['operation'], job_lifecycle.operation_id('exec_1', 'exhausted'))
            self.assertEqual(third['operation'], job_lifecycle.operation_id('exec_2', 'started'))
            self.assertEqual(fifth['operation'], job_lifecycle.operation_id('exec_3', 'started'))
            self.assertEqual(sixth['operation'], job_lifecycle.operation_id('exec_3', 'complete'))

    def test_publish_keeps_real_transitions_distinct_from_success_and_does_not_infer_completion(self):
        stub = StubPublisher()
        job = {'id': 'exec_obs', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            job_lifecycle.publish(db, job, 'started', stub)
            job_lifecycle.publish(db, job, 'exhausted', stub, {'transcript_available': True})
            job_lifecycle.publish(db, job, 'cancelled', stub, {'reason': 'operator'})
            job_lifecycle.publish(db, job, 'failed', stub, {'error': 'runtime_error'})

            self.assertEqual(
                [call['type'] for call in stub.calls],
                ['ephemeral.started', 'ephemeral.exhausted', 'ephemeral.cancelled', 'ephemeral.failed'],
            )
            # Publishing observations must not mutate job state or invent success/completion fields.
            self.assertEqual(job['state'], 'running')
            self.assertEqual(storage.require(db, 'ephemera', 'exec_obs')['state'], 'running')
            for call in stub.calls:
                self.assertEqual(set(call['payload']), {'parent', 'job', 'execution', 'details'})
                self.assertNotIn('success', call['payload'])
                self.assertNotIn('complete', call['payload'])

    def test_publish_durable_ordinary_delivery_and_legacy_agent_jobs_untouched(self):
        stub = StubPublisher(durable=True)
        job = {'id': 'exec_dur', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            event = job_lifecycle.publish(db, job, 'exhausted', stub, {'transcript_available': True})
            stored_events = storage.events(db, 'agent.lifecycle.exec_dur')
            self.assertEqual(len(stored_events), 1)
            self.assertEqual(stored_events[0]['id'], event['id'])
            self.assertEqual(stored_events[0]['type'], 'ephemeral.exhausted')
            self.assertEqual(stored_events[0]['publisher'], 'runtime')
            self.assertEqual(stored_events[0]['payload'], {
                'parent': 'planner',
                'job': 'exec_dur',
                'execution': 'exec_dur',
                'details': {'transcript_available': True},
            })
            deliveries = [dict(row) for row in db.execute('SELECT * FROM deliveries')]
            self.assertEqual(len(deliveries), 1)
            self.assertEqual(deliveries[0]['target'], 'planner')
            self.assertEqual(deliveries[0]['subscription'], 'job.lifecycle.exec_dur')
            self.assertEqual(deliveries[0]['status'], 'pending')
            self.assertIsNone(storage.get(db, 'streams', 'agent.jobs'))

    def test_validation_rejects_invalid_inputs(self):
        stub = StubPublisher()
        job = {'id': 'exec_val', 'parent': 'planner', 'state': 'running'}
        with storage.transaction(self.root) as db:
            with self.assertRaises(ValueError):
                job_lifecycle.publish(db, job, '', stub)
            with self.assertRaises(ValueError):
                job_lifecycle.publish(db, job, 'ephemeral.started', stub)
            with self.assertRaises(ValueError):
                job_lifecycle.publish(db, job, 'bad kind', stub)
            with self.assertRaises(TypeError):
                job_lifecycle.publish(db, job, 'started', stub, details='not-a-dict')
            with self.assertRaises(TypeError):
                job_lifecycle.publish(db, job, 'started', 'not-callable')
            with self.assertRaises(ValueError):
                job_lifecycle.ensure(db, {'id': 'exec_no_parent'})
            with self.assertRaises(ValueError):
                job_lifecycle.ensure(db, {'parent': 'planner'})


if __name__ == '__main__':
    unittest.main()


def test_inference_failures_reach_parent_durably_without_phase_change(tmp_path):
    from cointos import lifecycle, service
    root = storage.initialize(tmp_path)
    job = {'id': 'job', 'parent': 'planner', 'state': 'interrupted'}
    with storage.transaction(root) as db:
        storage.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
        storage.put(db, 'actors', 'job', {'execution': 'job', 'identity': 'planner', 'ephemeral': True})
        storage.put(db, 'ephemera', 'job', job)
        job_lifecycle.ensure(db, job)
        record = {'seq': 11, 'owner': 'job', 'kind': 'inference.failed', 'at': 1,
                  'data': {'id': 'request', 'reason': 'model_unavailable', 'retrying': False}}
        lifecycle.materialize(db, record, service.publish_tx)
        lifecycle.materialize(db, record, service.publish_tx)
        events = [e for e in storage.events(db) if e['type'] == 'ephemeral.inference.failed']
        assert len(events) == 1
        assert events[0]['payload']['details']['reason'] == 'model_unavailable'
        assert db.execute('SELECT COUNT(*) FROM deliveries WHERE target=?', ('planner',)).fetchone()[0] == 1
