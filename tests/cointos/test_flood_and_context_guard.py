"""Focused tests for delivery flood pacing and non-compacting context guard."""
import contextlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from cointos import service, storage as dbs
from cointos_router import policy

pytestmark = pytest.mark.usefixtures('event_connections')


def _pending(root):
    with contextlib.closing(dbs.connect(root)) as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM deliveries WHERE status='pending' ORDER BY rowid")]


class DeliveryFloodTests(unittest.IsolatedAsyncioTestCase):
    async def test_stopped_execution_classifies_entire_backlog_without_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {}}
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'timer', {'id': 'timer'})
                dbs.put(db, 'ephemera', 'job', {
                    'id': 'job', 'parent': '__interactive__', 'state': 'stopped',
                    'backend_location': 'hosted', 'provider': 'openai'})
                dbs.put(db, 'subscriptions', 'watch', {
                    'id': 'watch', 'stream': 'timer', 'target': '__interactive__',
                    'execution': 'job'})
            for index in range(9):
                service.publish(state, {'id': 'event-' + str(index),
                                        'stream': 'timer', 'type': 'timer.due', 'payload': {}})
            calls = []

            async def fake_runtime(_service, path, body=None):
                calls.append(path)
                self.assertEqual(path, 'instances/job/status')
                return {'instance': {'id': 'job', 'state': 'stopped'},
                        'phase': 'stopped', 'requests': [], 'revision': 1}

            with contextlib.closing(dbs.connect(root)) as db:
                rows, subscriptions = service._pending_deliveries(db)
            with patch.object(service, 'runtime', fake_runtime):
                await service._deliver_batch(state, rows, subscriptions)
            # Reuses the stopped snapshot across the backlog within one batch
            # while still classifying every pending row and refunding pacing slots.
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(_pending(root)), 9)
            self.assertTrue(all(row['error'] == 'job is explicitly stopped; delivery retained'
                                and row['request'] is None for row in _pending(root)))
            self.assertTrue(all(entry['count'] == 0
                                for entry in state['delivery_pacing'].values()))

            # A repeated batch over the already-classified stopped backlog makes
            # one status check and opens zero SQLite write transactions.
            calls.clear()
            with contextlib.closing(dbs.connect(root)) as db:
                rows, subscriptions = service._pending_deliveries(db)
            with patch.object(service, 'runtime', fake_runtime), \
                 patch.object(dbs, 'transaction', side_effect=AssertionError('unexpected write transaction')):
                await service._deliver_batch(state, rows, subscriptions, respect_backoff=False)
            self.assertEqual(len(calls), 1)

    async def test_provider_directory_restriction_ends_delivery_instead_of_retrying(self):
        # A completed interactive job pinned to github-copilot outside ~/Work can
        # never be revived. Retrying left the row pending forever and raised
        # pipeline.delivery_stuck; the delivery must end as undeliverable.
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {}}
            with dbs.transaction(root) as db:
                dbs.put(db, 'streams', 'timer', {'id': 'timer'})
                dbs.put(db, 'ephemera', 'job', {
                    'id': 'job', 'parent': '__interactive__', 'state': 'complete',
                    'backend': 'github-copilot/gemini-4-neon',
                    'backend_explicit': True,
                    'backend_location': 'hosted', 'provider': 'github-copilot'})
                dbs.put(db, 'subscriptions', 'messages.job', {
                    'id': 'messages.job', 'stream': 'timer', 'target': '__interactive__',
                    'execution': 'job', 'revive_on_delivery': True})
            service.publish(state, {'id': 'event-1', 'stream': 'timer',
                                    'type': 'timer.due', 'payload': {}})

            async def fake_runtime(_service, path, body=None):
                self.assertEqual(path, 'instances/job/status')
                return {'instance': {'id': 'job', 'state': 'complete'},
                        'phase': 'complete', 'requests': [], 'revision': 1}

            async def blocked_revival(*_args, **_kwargs):
                raise policy.ProviderDirectoryRestriction('GitHub Copilot is restricted to ~/Work')

            with contextlib.closing(dbs.connect(root)) as db:
                rows, subscriptions = service._pending_deliveries(db)
            with patch.object(service, 'runtime', fake_runtime), \
                 patch.object(service, 'revive_ephemeral', blocked_revival):
                await service._deliver_batch(state, rows, subscriptions)

            self.assertEqual(_pending(root), [])
            with contextlib.closing(dbs.connect(root)) as db:
                row = db.execute("SELECT status, error FROM deliveries").fetchone()
            self.assertEqual(row['status'], 'undeliverable')
            self.assertIn('permanent provider-policy rejection', row['error'])
            self.assertIn('restricted to ~/Work', row['error'])

    async def test_owner_backoff_clear_keeps_unrelated_stopped_jobs_in_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {'poll_seconds': 2.0}}
            with dbs.transaction(root) as db:
                dbs.put(db, 'actors', 'flapping-job', {'identity': 'alice', 'execution': 'flapping-job', 'ephemeral': True})
                dbs.put(db, 'actors', 'alice-exec', {'identity': 'alice', 'execution': 'alice-exec', 'ephemeral': False})
                dbs.put(db, 'actors', 'stopped-job', {'identity': '__interactive__', 'execution': 'stopped-job', 'ephemeral': True})
                dbs.put(db, 'ephemera', 'flapping-job', {'id': 'flapping-job', 'origin': 'flapping-origin', 'parent': 'alice'})
                dbs.put(db, 'ephemera', 'stopped-job', {'id': 'stopped-job', 'parent': '__interactive__', 'state': 'stopped'})
            now = 1000.0
            service._record_delivery_failure(state, 'd-stopped', now, held=True, target=None, execution='stopped-job')
            service._record_delivery_failure(state, 'd-flapping', now, held=True, target=None, execution='flapping-job')
            service._record_delivery_failure(state, 'd-origin', now, held=True, target=None, execution='flapping-origin')
            service._record_delivery_failure(state, 'd-alice', now, held=True, target='alice', execution=None)

            # Unrelated ephemeral daemon.ready/resume must not wake stopped-job or alice.
            service._clear_owner_delivery_backoff(state, 'flapping-job')
            self.assertIn('d-stopped', state['delivery_backoff'])
            self.assertIn('d-alice', state['delivery_backoff'])
            self.assertNotIn('d-flapping', state['delivery_backoff'])
            self.assertNotIn('d-origin', state['delivery_backoff'])

            # Persistent identity daemon.ready/resume clears alice, not unrelated stopped-job.
            service._clear_owner_delivery_backoff(state, 'alice-exec')
            self.assertIn('d-stopped', state['delivery_backoff'])
            self.assertNotIn('d-alice', state['delivery_backoff'])

            # Stopped job's own resume clears its held deliveries.
            service._clear_owner_delivery_backoff(state, 'stopped-job')
            self.assertNotIn('d-stopped', state['delivery_backoff'])

    async def test_held_retries_do_not_starve_later_rows_of_same_subscription(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {
                'delivery_burst_limit': 8, 'delivery_subscription_burst_limit': 6}}
            subscriptions = {'watch': {'id': 'watch', 'stream': 'timer',
                                       'execution': 'stopped-job'}}
            with dbs.transaction(root) as db:
                for index in range(9):
                    db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                               (str(index), 'evt-' + str(index), '__interactive__',
                                'watch', 'pending', None, None))
            attempted = []

            async def fake_deliver(_service, row):
                attempted.append(row['id'])
                if row['id'] != '8':
                    raise service.DeliveryHeld('job is explicitly stopped; delivery retained')
                with dbs.transaction(root) as db:
                    db.execute("UPDATE deliveries SET status='accepted' WHERE id=?", (row['id'],))

            with patch.object(service, 'deliver', fake_deliver):
                await service._deliver_batch(state, _pending(root), subscriptions)
            self.assertEqual(attempted, [str(index) for index in range(9)])
            self.assertEqual(len(_pending(root)), 8)
            self.assertTrue(all(row['error'] == 'job is explicitly stopped; delivery retained'
                                for row in _pending(root)))
            self.assertTrue(all(entry['count'] == 1
                                for entry in state['delivery_pacing'].values()))

    async def test_critical_hold_does_not_refund_previous_ordinary_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'config': {}}
            subscriptions = {'critical': {'id': 'critical', 'action': 'respawn'}}
            with dbs.transaction(root) as db:
                db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                           ('held', 'evt', 'worker', 'critical', 'pending', None, None))

            async def fake_deliver(_service, row):
                raise service.DeliveryHeld('identity is inactive; delivery retained')

            with patch.object(service, 'deliver', fake_deliver):
                attempted, failed, _ = await service._deliver_batch(
                    state, _pending(root), subscriptions)
            self.assertEqual(attempted, {'held'})
            self.assertEqual(failed, {'held'})
            self.assertNotIn('delivery_pacing', state)
            self.assertIn('held', state['delivery_backoff'])

    def test_job_lifecycle_observations_do_not_bypass_flood_pacing(self):
        self.assertFalse(service._delivery_is_critical({'stream': 'agent.lifecycle.child', 'id': 'job.lifecycle.child'}))
        self.assertFalse(service._delivery_is_critical({'stream': 'system.tools', 'system_default': True}))
        self.assertTrue(service._delivery_is_critical({'action': 'respawn'}))

    def test_delivery_idle_timeout_honors_budget_expiry_and_failure_backoff(self):
        state = {'delivery_retry_at': 110.0,
                 'delivery_backoff': {'failed': {'next_at': 140.0}}}
        self.assertEqual(service._delivery_idle_timeout(state, 100.0), 10.0)
        state['delivery_backoff']['failed']['next_at'] = 105.0
        self.assertEqual(service._delivery_idle_timeout(state, 100.0), 5.0)
        self.assertEqual(service._delivery_idle_timeout(state, 120.0), 0.1)
        self.assertEqual(service._delivery_idle_timeout({}, 100.0), 60.0)

    async def test_synthetic_owners_pace_and_interleave_independent_executions(self):
        for target in ('__interactive__', '__standalone__'):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                root = dbs.initialize(Path(directory))
                state = {'root': root, 'config': {
                    'delivery_burst_limit': 2, 'delivery_subscription_burst_limit': 2,
                    'delivery_burst_window_seconds': 60.0}}
                subscriptions = {
                    name: {'id': name, 'stream': 'agent.messages', 'execution': execution}
                    for name, execution in (
                        ('held', 'stopped-job'), ('busy-a', 'busy-job'),
                        ('busy-b', 'busy-job'), ('ready', 'ready-job'))
                }
                rows = []
                with dbs.transaction(root) as db:
                    for sub in subscriptions:
                        for index in range(3):
                            delivery = sub + '-' + str(index)
                            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                                       (delivery, 'evt-' + delivery, target, sub, 'pending', None, None))
                            rows.append({'id': delivery, 'target': target,
                                         'subscription': sub, 'status': 'pending', 'error': None})
                attempted = []

                async def fake_deliver(_service, row):
                    attempted.append(row['id'])
                    if row['subscription'] == 'held':
                        raise ValueError('job is explicitly stopped; delivery retained')
                    with dbs.transaction(root) as db:
                        db.execute("UPDATE deliveries SET status='accepted' WHERE id=?", (row['id'],))

                with patch.object(service, 'deliver', fake_deliver):
                    await service._deliver_batch(state, rows, subscriptions)
                    # Repeated held retries cannot borrow another execution's budget.
                    await service._deliver_batch(state, _pending(root), subscriptions)
                self.assertEqual(attempted[:3], ['held-0', 'busy-a-0', 'ready-0'])
                self.assertEqual(len(attempted), 6)
                self.assertEqual(sum(item.startswith('ready-') for item in attempted), 2)
                # Separate subscriptions still share their actual execution's cap.
                self.assertEqual(sum(item.startswith('busy-') for item in attempted), 2)

    async def test_burst_pacing_fairness_and_critical_exemption(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            config = {'delivery_burst_limit': 3, 'delivery_subscription_burst_limit': 3,
                      'delivery_burst_window_seconds': 60.0}
            state = {'root': root, 'config': config, 'url': 'http://fixture'}

            rows = []
            with dbs.transaction(root) as db:
                def add(delivery, target, subscription):
                    db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                               (delivery, 'evt-' + delivery, target, subscription, 'pending', None, None))
                    rows.append({'id': delivery, 'event': 'evt-' + delivery, 'target': target,
                                 'subscription': subscription, 'status': 'pending', 'request': None,
                                 'error': None})
                for index in range(10):
                    add('librarian-%s' % index, 'librarian', 'watch-librarian')
                for index in range(2):
                    add('planner-%s' % index, 'planner', 'watch-planner')
                # Critical work arrives last but still must never wait behind the flood.
                add('respawn', 'librarian', 'exhaustion.librarian')

            subscriptions = {
                'watch-librarian': {'id': 'watch-librarian', 'stream': 'files', 'target': 'librarian'},
                'watch-planner': {'id': 'watch-planner', 'stream': 'files', 'target': 'planner'},
                'exhaustion.librarian': {'id': 'exhaustion.librarian', 'stream': 'agent.lifecycle',
                                         'target': 'librarian', 'action': 'respawn'},
            }
            delivered = []

            async def fake_deliver(_service, row):
                delivered.append(row['id'])
                with dbs.transaction(root) as db:
                    db.execute("UPDATE deliveries SET status='accepted' WHERE id=?", (row['id'],))

            with patch.object(service, 'deliver', fake_deliver):
                await service._deliver_batch(state, rows, subscriptions)

            self.assertEqual(delivered[0], 'respawn')
            self.assertEqual(sum(item.startswith('librarian-') for item in delivered), 3)
            self.assertEqual(sum(item.startswith('planner-') for item in delivered), 2)
            self.assertEqual(len(_pending(root)), 7)
            # Budget deferral schedules a retry even if no external event arrives.
            expiry = min(entry['start'] + 60.0 for entry in state['delivery_pacing'].values())
            self.assertEqual(state['delivery_retry_at'], expiry)
            self.assertEqual(service._delivery_idle_timeout(state, expiry - 7.0), 7.0)

            # A second pass inside the same window makes no progress for the flooded target,
            # but cannot consume another target's budget either.
            with patch.object(service, 'deliver', fake_deliver):
                await service._deliver_batch(state, _pending(root), subscriptions)
            self.assertEqual(len(delivered), 6)

            # Reopening the window resumes pacing without touching critical rows.
            for entry in state['delivery_pacing'].values():
                entry['start'] -= 120
            with patch.object(service, 'deliver', fake_deliver):
                await service._deliver_batch(state, _pending(root), subscriptions)
            self.assertEqual(sum(item.startswith('librarian-') for item in delivered), 6)
            self.assertEqual(len(_pending(root)), 4)

    async def test_per_subscription_budget_is_independent_of_target_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state = {'root': root, 'url': 'http://fixture', 'config': {
                'delivery_burst_limit': 10, 'delivery_subscription_burst_limit': 2,
                'delivery_burst_window_seconds': 60.0}}
            rows = []
            with dbs.transaction(root) as db:
                for subscription in ('sub-a', 'sub-b'):
                    for index in range(3):
                        delivery = subscription + '-' + str(index)
                        db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                                   (delivery, 'evt-' + delivery, 'shared', subscription,
                                    'pending', None, None))
                        rows.append({'id': delivery, 'event': 'evt-' + delivery, 'target': 'shared',
                                     'subscription': subscription, 'status': 'pending',
                                     'request': None, 'error': None})
            subscriptions = {
                'sub-a': {'id': 'sub-a', 'stream': 'files', 'target': 'shared'},
                'sub-b': {'id': 'sub-b', 'stream': 'files', 'target': 'shared'},
            }
            delivered = []

            async def fake_deliver(_service, row):
                delivered.append(row['id'])
                with dbs.transaction(root) as db:
                    db.execute("UPDATE deliveries SET status='accepted' WHERE id=?", (row['id'],))

            with patch.object(service, 'deliver', fake_deliver):
                await service._deliver_batch(state, rows, subscriptions)

            self.assertEqual(len(delivered), 4)
            self.assertEqual(sum(item.startswith('sub-a-') for item in delivered), 2)
            self.assertEqual(sum(item.startswith('sub-b-') for item in delivered), 2)
            self.assertEqual(len(_pending(root)), 2)


class ContextGuardTests(unittest.IsolatedAsyncioTestCase):
    def _seed(self, root, identity='worker', compaction=False, reset_threshold=None):
        folder = root / 'identities' / identity
        (folder / '.knowledge' / 'where' / 'am').mkdir(parents=True)
        (folder / '.knowledge' / 'where' / 'am' / 'i.md').write_text(
            '# Identity\n\nYou are ' + identity + '.\n')
        definition = {'id': identity, 'context': identity + ' identity', 'compaction': compaction}
        if reset_threshold is not None:
            definition['context_reset_threshold'] = reset_threshold
        (folder / 'agent.json').write_text(json.dumps(definition))
        instance = 'inst-' + identity
        with dbs.transaction(root) as db:
            dbs.put(db, 'streams', 'files', {'id': 'files'})
            dbs.put(db, 'identities', identity, {
                'id': identity, 'state': 'active', 'instance': instance,
                'backend': 'local', 'backend_location': 'local', 'station': None,
                'definition': {'id': identity}, 'compaction': compaction,
            })
            dbs.put(db, 'subscriptions', 'watch-' + identity, {
                'id': 'watch-' + identity, 'stream': 'files', 'target': identity,
            })
        state = {'root': root, 'config': {'poll_seconds': 0.25}, 'url': 'http://fixture'}
        service.publish(state, {'stream': 'files', 'type': 'changed',
                                'payload': {'text': 'payload'}, 'id': 'evt-' + identity})
        with dbs.transaction(root) as db:
            row = dict(db.execute("SELECT * FROM deliveries").fetchone())
            request = {'id': 'delivery_' + row['id'], 'text': 'full event payload',
                       'mode': 'inject', '_recipient': instance}
            db.execute("UPDATE deliveries SET request=? WHERE id=?",
                       (dbs.canonical(request), row['id']))
        with contextlib.closing(dbs.connect(root)) as db:
            return state, instance, dict(db.execute("SELECT * FROM deliveries").fetchone())

    def _runtime(self, usage, limit=1000):
        calls = []

        async def fake(_service, path, body=None):
            calls.append((path, body))
            if path == 'metrics':
                return {'instances': {usage['instance']: {
                    'tokens': {'latest': {'total_tokens': usage['used'] * 100}}}}}
            if path == 'backends':
                return {'local': {'location': 'local', 'context': limit * 100}}
            if path.startswith('instances/') and path.endswith('/status'):
                return {'instance': {'id': path.split('/')[1], 'state': 'idle'},
                        'requests': [], 'revision': 1, 'phase': 'idle'}
            if path == 'instances/' + usage['instance'] + '/inputs':
                return body
            return {}
        return calls, fake

    def _inputs(self, calls, instance):
        return [body for path, body in calls if path == 'instances/' + instance + '/inputs']

    async def test_operator_interrupt_does_not_release_ordinary_events(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, ordinary = self._seed(root)
            calls, fake = self._runtime({'instance': instance, 'used': 900})
            message = {'text': '!i  \n hold on', 'entities': [{'offset': 5, 'length': 4}]}
            service.publish(state, {'stream': 'files', 'type': 'telegram.message', 'id': 'urgent',
                'payload': {'route': 'bound', 'message': message, 'event': message}}, publisher='source:bot')
            urgent = _pending(root)[-1]
            with patch.object(service, 'runtime', fake):
                self.assertIs(await service.deliver(state, ordinary), service.CONTEXT_GUARD_HELD)
                await service.deliver(state, urgent)
                self.assertIs(await service.deliver(state, ordinary), service.CONTEXT_GUARD_HELD)
            notice, delivered = self._inputs(calls, instance)
            self.assertIn('refresh_context', notice['text'])
            self.assertIn('hold on', delivered['text'])
            self.assertNotIn('!i', delivered['text'])
            self.assertEqual(delivered['mode'], 'inject')
            payload = json.loads((root/'identities/worker/events'/(urgent['event']+'.json')).read_text())['payload']
            self.assertEqual(payload['event'], payload['message'])
            self.assertEqual(payload['message']['entities'][0]['offset'], 0)
            self.assertEqual(len(_pending(root)), 1)

    async def test_identity_reset_threshold_holds_before_generic_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, row = self._seed(root, compaction=False, reset_threshold=0.65)
            calls, fake = self._runtime({'instance': instance, 'used': 700})
            with patch.object(service, 'runtime', fake):
                await service.deliver(state, row)
            inputs = self._inputs(calls, instance)
            self.assertEqual(len(inputs), 1)
            self.assertIn('Context usage reached 70%', inputs[0]['text'])
            self.assertNotIn('full event payload', inputs[0]['text'])
            with contextlib.closing(dbs.connect(root)) as db:
                self.assertEqual(dict(db.execute(
                    "SELECT * FROM deliveries").fetchone())['status'], 'pending')

    async def test_near_limit_holds_payload_and_sends_one_notice_then_delivers_after_rollover(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, row = self._seed(root, compaction=False)
            usage = {'instance': instance, 'used': 900}
            calls, fake = self._runtime(usage)

            with patch.object(service, 'runtime', fake):
                await service.deliver(state, row)
                held_inputs = self._inputs(calls, instance)
                self.assertEqual(len(held_inputs), 1)
                self.assertIn('held until your context refresh completes', held_inputs[0]['text'])
                self.assertIn('refresh_context', held_inputs[0]['text'])
                self.assertNotIn('full event payload', held_inputs[0]['text'])
                with contextlib.closing(dbs.connect(root)) as db:
                    self.assertEqual(dict(db.execute(
                        "SELECT * FROM deliveries").fetchone())['status'], 'pending')

                # Repeated ticks in the same context window never spam the agent.
                await service.deliver(state, row)
                self.assertEqual(len(self._inputs(calls, instance)), 1)

                # A short auxiliary request cannot reopen a latched execution.
                usage['used'] = 100
                await service.deliver(state, row)
                self.assertEqual(len(self._inputs(calls, instance)), 1)
                # A genuine replacement receives the retained event normally.
                with dbs.transaction(root) as db:
                    ident = dbs.require(db, 'identities', 'worker')
                    ident['instance'] = 'fresh-worker'
                    dbs.put(db, 'identities', 'worker', ident)
                    control = dbs.require(db, 'context_controls', 'worker')
                    control['state'] = 'complete'
                    dbs.put(db, 'context_controls', 'worker', control)
                instance = 'fresh-worker'
                usage['instance'] = instance
                await service.deliver(state, row)
                delivered = self._inputs(calls, instance)
                self.assertEqual(len(delivered), 1)
                self.assertIn('full event payload', delivered[-1]['text'])
                with contextlib.closing(dbs.connect(root)) as db:
                    self.assertEqual(dict(db.execute(
                        "SELECT * FROM deliveries").fetchone())['status'], 'accepted')

    async def test_non_compacting_with_headroom_receives_normal_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, row = self._seed(root, compaction=False)
            calls, fake = self._runtime({'instance': instance, 'used': 100})
            with patch.object(service, 'runtime', fake):
                await service.deliver(state, row)
            inputs = self._inputs(calls, instance)
            self.assertEqual(len(inputs), 1)
            self.assertIn('full event payload', inputs[0]['text'])
            self.assertNotIn('waiting after you yield', inputs[0]['text'])

    async def test_large_held_backlog_stays_cheap_and_enters_bounded_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, _ = self._seed(root, compaction=False, reset_threshold=0.65)
            state['config'].update({
                'delivery_burst_limit': 1000, 'delivery_subscription_burst_limit': 1000,
                'delivery_burst_window_seconds': 60.0})
            # A held push backlog: many events queued for one non-compacting identity.
            with dbs.transaction(root) as db:
                db.execute("DELETE FROM deliveries")
                for index in range(200):
                    event_id = 'evt-backlog-' + str(index)
                    db.execute(
                        "INSERT INTO events(id,stream,type,payload,publisher,at) VALUES(?,?,?,?,?,?)",
                        (event_id, 'files', 'changed', '{}', 'system', time.time()))
                    db.execute(
                        "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                        ('delivery-backlog-' + str(index), event_id, 'worker',
                         'watch-worker', 'pending', None, None))
            with contextlib.closing(dbs.connect(root)) as db:
                rows, subscriptions = service._pending_deliveries(db)
            self.assertEqual(len(rows), 200)
            calls, fake = self._runtime({'instance': instance, 'used': 700})

            with patch.object(service, 'runtime', fake):
                attempted, failed, _ = await service._deliver_batch(
                    state, rows, subscriptions, respect_backoff=True)

            # One guard classification for the whole batch: cost is per recipient,
            # not per held delivery.
            paths = [path for path, _body in calls]
            self.assertEqual(paths.count('telemetry'), 1)
            self.assertLessEqual(paths.count('backends'), 1)
            self.assertLessEqual(sum(path.endswith('/status') for path in paths), 1)
            self.assertLessEqual(len(calls), 5)
            self.assertEqual(len(attempted), 200)
            self.assertEqual(len(failed), 200)
            pending = _pending(root)
            self.assertEqual(len(pending), 200)
            self.assertTrue(all(row['error'] == 'context pressure; delivery retained'
                                for row in pending))
            self.assertEqual(len(state['delivery_backoff']), 200)

            # With bounded backoff recorded, the next push wake skips the whole
            # held backlog and spends no runtime round trips, so the cursor advances.
            for entry in state['delivery_backoff'].values():
                entry['next_at'] = time.monotonic() + 60.0
            calls.clear()
            with contextlib.closing(dbs.connect(root)) as db:
                rows, subscriptions = service._pending_deliveries(db)
            with patch.object(service, 'runtime', fake):
                attempted, failed, _ = await service._deliver_batch(
                    state, rows, subscriptions, respect_backoff=True)
            self.assertEqual(attempted, set())
            self.assertEqual(failed, set())
            self.assertEqual(calls, [])

    async def test_compacting_agent_with_high_usage_still_receives_normal_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = dbs.initialize(Path(directory))
            state, instance, row = self._seed(root, compaction=True)
            calls, fake = self._runtime({'instance': instance, 'used': 990})
            with patch.object(service, 'runtime', fake):
                await service.deliver(state, row)
            inputs = self._inputs(calls, instance)
            self.assertEqual(len(inputs), 1)
            self.assertIn('full event payload', inputs[0]['text'])
            self.assertNotIn('waiting after you yield', inputs[0]['text'])
            with contextlib.closing(dbs.connect(root)) as db:
                self.assertEqual(dict(db.execute(
                    "SELECT * FROM deliveries").fetchone())['status'], 'accepted')


if __name__ == '__main__':
    unittest.main()
