"""Tests for cointos.retention privacy pruning."""
import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from cointos import retention, service as svc, storage as dbs


def _make_identity(ident, *, diagnostics=False, event_history=None, instance=None):
    definition = {
        'id': ident,
        'backend': 'local-mock',
        'station': 'st1',
    }
    if diagnostics is not None:
        definition['privacy'] = {'diagnostics': diagnostics}
    if event_history is not None:
        definition['event_history'] = event_history
    return {
        'id': ident,
        'definition': definition,
        'instance': instance or f'exec_{ident}',
        'station': 'st1',
        'backend': 'local-mock',
        'state': 'active',
        'compaction': True,
    }


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n')


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = dbs.initialize(Path(self.tmp.name) / 'state')
        self.service = {'root': self.root}
        with dbs.transaction(self.root) as db:
            for stream in ('agent.messages', 'user.messages', 'agent.jobs', 'agent.lifecycle', 'telegram.in'):
                dbs.put(db, 'streams', stream, {'id': stream})

    def tearDown(self):
        self.tmp.cleanup()

    def _event_row(self, event_id):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dict(db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone())

    def _delivery_row(self, delivery_id):
        with contextlib.closing(dbs.connect(self.root)) as db:
            return dict(db.execute('SELECT * FROM deliveries WHERE id=?', (delivery_id,)).fetchone())

    def test_released_window_and_late_delivery_revisit_old_events(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice'))
            protected = svc.publish_tx(db, 'user.messages', 'text', {'text': 'kept'}, 'alice', 'protected')
            late = svc.publish_tx(db, 'user.messages', 'text', {'text': 'later'}, 'bob', 'later')
        window = self.root / 'identities/alice/context/window.json'
        _write_json(window, {'events': [protected['id']]})
        cache = {}
        self.assertFalse(retention._plan(self.root, set(), cache)['event_tombstones'])
        _write_json(window, {'events': []})
        with dbs.transaction(self.root) as db:
            db.execute("INSERT INTO deliveries(id,event,target,status) VALUES('late',?,'alice','accepted')",
                       (late['id'],))
        planned = retention._plan(self.root, set(), cache)['event_tombstones']
        self.assertEqual({e['id'] for e in planned}, {protected['id'], late['id']})
        self.assertEqual(retention._plan(self.root, set(), cache)['event_tombstones'], planned)

    def test_tombstone_publication_idempotency_preserves_fingerprint(self):
        secret_text = 'TOP_SECRET_IDEMPOTENCY_PAYLOAD_9991'
        with dbs.transaction(self.root) as db:
            ident = _make_identity('alice', diagnostics=False)
            dbs.put(db, 'identities', 'alice', ident)
            dbs.put(db, 'subscriptions', 'sub.alice', {
                'id': 'sub.alice', 'stream': 'agent.messages', 'target': 'alice',
                'equals': {'payload.to': 'alice'},
            })
            ev = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': secret_text},
                'bob', 'op-unique-1', at=100.0,
            )
            delivery_id = db.execute('SELECT id FROM deliveries WHERE event=?', (ev['id'],)).fetchone()['id']
            req_body = dbs.canonical({'id': 'req_done_1', 'text': secret_text, 'mode': 'inject'})
            db.execute("UPDATE deliveries SET status='accepted', request=? WHERE id=?", (req_body, delivery_id))

        _write_json(self.root/'identities/alice/context/window.json',{'events':[]})
        before = self._event_row(ev['id'])
        result = retention.prune(self.service, completed_requests={'req_done_1'})

        self.assertEqual(result['events_tombstoned'], 1)
        self.assertEqual(result['delivery_requests_scrubbed'], 1)
        self.assertTrue(result['vacuumed'])

        after = self._event_row(ev['id'])
        self.assertEqual(json.loads(after['payload']), {'content_retained': False})
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['seq'], before['seq'])
        self.assertEqual(after['operation'], before['operation'])
        self.assertEqual(after['fingerprint'], before['fingerprint'])
        self.assertIsNone(self._delivery_row(delivery_id)['request'])

        # Retrying publication with identical operation and original payload succeeds idempotently
        # without inserting a new event or creating new deliveries.
        with dbs.transaction(self.root) as db:
            replayed = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': secret_text},
                'bob', 'op-unique-1', at=100.0,
            )
            event_count = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            delivery_count = db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0]

        self.assertEqual(replayed['id'], ev['id'])
        self.assertEqual(replayed['seq'], before['seq'])
        self.assertEqual(replayed['payload'], {'content_retained': False})
        self.assertEqual(event_count, 1)
        self.assertEqual(delivery_count, 1)

        # Reusing the same operation with different content still fails fingerprint verification.
        with self.assertRaises(ValueError):
            with dbs.transaction(self.root) as db:
                svc.publish_tx(
                    db, 'agent.messages', 'message.sent',
                    {'to': 'alice', 'text': 'DIFFERENT_CONTENT'},
                    'bob', 'op-unique-1', at=100.0,
                )

        # Verify VACUUM + WAL checkpoint removed plaintext from SQLite files on disk.
        db_bytes = (self.root / 'events.sqlite3').read_bytes()
        wal_path = self.root / 'events.sqlite3-wal'
        wal_bytes = wal_path.read_bytes() if wal_path.exists() else b''
        self.assertNotIn(secret_text.encode(), db_bytes)
        self.assertNotIn(secret_text.encode(), wal_bytes)

        # Second prune is a no-op and does not VACUUM.
        with mock.patch.object(retention, '_vacuum_and_checkpoint') as vacuum_mock:
            second = retention.prune(self.service, completed_requests={'req_done_1'})
        self.assertEqual(second, {
            'events_tombstoned': 0,
            'delivery_requests_scrubbed': 0,
            'ephemera_compacted': 0,
            'event_files_deleted': 0,
            'obligations_scrubbed': 0,
            'sources_scrubbed': 0,
            'vacuumed': False,
        })
        vacuum_mock.assert_not_called()

    def test_active_work_protected_across_deliveries_requests_obligations_and_timers(self):
        with dbs.transaction(self.root) as db:
            ident = _make_identity('alice', diagnostics=False)
            dbs.put(db, 'identities', 'alice', ident)
            dbs.put(db, 'streams', 'agent.schedule.alice', {'id': 'agent.schedule.alice'})

            # Events for every active delivery state plus incomplete accepted request.
            ev_window = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'in window'}, 'bob', 'op-win', at=1.0)
            ev_pending = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'pending'}, 'bob', 'op-pend', at=2.0)
            ev_admitting = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'admitting'}, 'bob', 'op-adm', at=3.0)
            ev_sending = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'sending'}, 'bob', 'op-snd', at=4.0)
            ev_uncertain = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'uncertain'}, 'bob', 'op-unc', at=5.0)
            ev_incomplete = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'alice', 'text': 'incomplete req'}, 'bob', 'op-inc', at=6.0)

            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_pend', ev_pending['id'], 'alice', 'sub', 'pending', dbs.canonical({'id': 'req_p'}), None))
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_adm', ev_admitting['id'], 'alice', 'sub', 'admitting', dbs.canonical({'id': 'req_a'}), None))
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_snd', ev_sending['id'], 'sink:tg', 'sub', 'sending', None, None))
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_unc', ev_uncertain['id'], 'sink:tg', 'sub', 'uncertain', None, None))
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_inc', ev_incomplete['id'], 'alice', 'sub', 'accepted', dbs.canonical({'id': 'req_still_running', 'text': 'keep me'}), None))

            # Obligations: one active, one completed.
            dbs.put(db, 'obligations', 'obligation.alice.1', {
                'id': 'obligation.alice.1', 'identity': 'alice', 'state': 'active', 'instruction': 'keep active obligation',
            })
            dbs.put(db, 'obligations', 'obligation.alice.2', {
                'id': 'obligation.alice.2', 'identity': 'alice', 'state': 'completed', 'instruction': 'scrub finished obligation',
            })

            # Timer sources:
            # 1) Future one-shot timer (not finished) -> keep message
            dbs.put(db, 'sources', 'schedule.alice.future', {
                'id': 'schedule.alice.future', 'kind': 'timer', 'stream': 'agent.schedule.alice',
                'at': '2030-01-01T00:00:00Z', 'message': 'future reminder',
            })
            dbs.put(db, 'cursors', 'schedule.alice.future', {'next': 1893456000.0})

            # 2) Recurring timer -> keep message
            dbs.put(db, 'sources', 'schedule.alice.daily', {
                'id': 'schedule.alice.daily', 'kind': 'timer', 'stream': 'agent.schedule.alice',
                'daily': '09:00', 'timezone': 'UTC', 'message': 'daily reminder',
            })
            dbs.put(db, 'cursors', 'schedule.alice.daily', {'next': 1893456000.0})

            # 3) Finished one-shot timer WITH pending delivery -> keep message
            dbs.put(db, 'sources', 'schedule.alice.finished_pending', {
                'id': 'schedule.alice.finished_pending', 'kind': 'timer', 'stream': 'agent.schedule.alice',
                'at': '2026-01-01T00:00:00Z', 'message': 'still delivering',
            })
            dbs.put(db, 'cursors', 'schedule.alice.finished_pending', {'next': 1767225600.0, 'finished': True})
            ev_timer_pend = svc.publish_tx(
                db, 'agent.schedule.alice', 'timer.due', {'instruction': 'still delivering'},
                'source:schedule.alice.finished_pending', 'op-timer-pend', at=7.0,
            )
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", ('d_timer_pend', ev_timer_pend['id'], 'alice', 'sub', 'pending', None, None))

            # 4) Finished one-shot timer WITH completed delivery -> scrub message
            dbs.put(db, 'sources', 'schedule.alice.finished_done', {
                'id': 'schedule.alice.finished_done', 'kind': 'timer', 'stream': 'agent.schedule.alice',
                'at': '2026-01-01T00:00:00Z', 'message': 'old timer instruction',
            })
            dbs.put(db, 'cursors', 'schedule.alice.finished_done', {'next': 1767225600.0, 'finished': True})
            ev_timer_done = svc.publish_tx(
                db, 'agent.schedule.alice', 'timer.due', {'instruction': 'old timer instruction'},
                'source:schedule.alice.finished_done', 'op-timer-done', at=8.0,
            )
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)", (
                'd_timer_done', ev_timer_done['id'], 'alice', 'sub', 'accepted',
                dbs.canonical({'id': 'req_timer_done'}), None,
            ))

        _write_json(self.root / 'identities/alice/context/window.json', {'version': 1, 'events': [ev_window['id']]})

        result = retention.prune(self.service, completed_requests={'req_timer_done'})

        self.assertEqual(result['events_tombstoned'], 1)  # only ev_timer_done
        self.assertEqual(result['delivery_requests_scrubbed'], 1)  # only d_timer_done
        self.assertEqual(result['obligations_scrubbed'], 1)  # only obligation.alice.2
        self.assertEqual(result['sources_scrubbed'], 1)  # only schedule.alice.finished_done
        self.assertTrue(result['vacuumed'])

        # All protected events retain their full payloads.
        for protected in (ev_window, ev_pending, ev_admitting, ev_sending, ev_uncertain, ev_incomplete, ev_timer_pend):
            self.assertEqual(json.loads(self._event_row(protected['id'])['payload']), protected['payload'])

        # Incomplete accepted request body is preserved.
        self.assertIsNotNone(self._delivery_row('d_inc')['request'])
        self.assertEqual(json.loads(self._delivery_row('d_inc')['request'])['id'], 'req_still_running')
        # Pending/admitting request bodies are preserved.
        self.assertIsNotNone(self._delivery_row('d_pend')['request'])
        self.assertIsNotNone(self._delivery_row('d_adm')['request'])

        with contextlib.closing(dbs.connect(self.root)) as db:
            # Obligations
            self.assertEqual(dbs.get(db, 'obligations', 'obligation.alice.1')['instruction'], 'keep active obligation')
            ob_done = dbs.get(db, 'obligations', 'obligation.alice.2')
            self.assertNotIn('instruction', ob_done)
            self.assertEqual(ob_done['state'], 'completed')

            # Timer sources
            self.assertEqual(dbs.get(db, 'sources', 'schedule.alice.future')['message'], 'future reminder')
            self.assertEqual(dbs.get(db, 'sources', 'schedule.alice.daily')['message'], 'daily reminder')
            self.assertEqual(dbs.get(db, 'sources', 'schedule.alice.finished_pending')['message'], 'still delivering')
            src_done = dbs.get(db, 'sources', 'schedule.alice.finished_done')
            self.assertNotIn('message', src_done)
            self.assertEqual(src_done['kind'], 'timer')

    def test_physical_stale_projection_deletion_and_ownership_rules(self):
        history_policy = {
            'max_events': 5,
            'trim_events': 2,
            'include': [{'stream': 'telegram.in', 'equals': {'payload.chat_id': 42}}],
        }
        with dbs.transaction(self.root) as db:
            alice = _make_identity('alice', diagnostics=False, event_history=history_policy)
            bob = _make_identity('bob', diagnostics=True)  # non-private
            dbs.put(db, 'identities', 'alice', alice)
            dbs.put(db, 'identities', 'bob', bob)
            dbs.put(db, 'actors', 'exec_alice', {'execution': 'exec_alice', 'identity': 'alice', 'ephemeral': False})

            # 1) Matched event_history rule
            ev_hist = svc.publish_tx(db, 'telegram.in', 'telegram.message', {'chat_id': 42, 'text': 'private tg'}, 'source:tg', 'op-h', at=1.0)
            # 2) Publisher identity
            ev_pub = svc.publish_tx(db, 'user.messages', 'message.sent', {'to': 'user', 'text': 'alice spoke'}, 'alice', 'op-p', at=2.0)
            # 3) Lifecycle metadata associated identity
            ev_life = svc.publish_tx(db, 'agent.lifecycle', 'context.exhausted', {'identity': 'alice', 'execution': 'exec_alice', 'detail': 'secret'}, 'runtime', 'op-l', at=3.0)
            # 4) In window -> keep both DB payload and file projection
            ev_keep = svc.publish_tx(db, 'telegram.in', 'telegram.message', {'chat_id': 42, 'text': 'current'}, 'source:tg', 'op-k', at=4.0)
            # 5) Non-private identity event -> untouched
            ev_bob = svc.publish_tx(db, 'agent.messages', 'message.sent', {'to': 'bob', 'text': 'bob private? no'}, 'bob', 'op-b', at=5.0)

        alice_events_dir = self.root / 'identities/alice/events'
        bob_events_dir = self.root / 'identities/bob/events'
        _write_json(self.root / 'identities/alice/context/window.json', {'version': 1, 'events': [ev_keep['id']]})
        _write_json(self.root / 'identities/bob/context/window.json', {'version': 1, 'events': []})

        for ev in (ev_hist, ev_pub, ev_life, ev_keep):
            _write_json(alice_events_dir / f"{ev['id']}.json", ev)
        _write_json(bob_events_dir / f"{ev_bob['id']}.json", ev_bob)

        result = retention.prune(self.service)

        self.assertEqual(result['events_tombstoned'], 3)
        self.assertEqual(result['event_files_deleted'], 3)
        self.assertTrue(result['vacuumed'])

        # Stale projection files physically deleted for private identity.
        for stale in (ev_hist, ev_pub, ev_life):
            self.assertFalse((alice_events_dir / f"{stale['id']}.json").exists())
            self.assertEqual(json.loads(self._event_row(stale['id'])['payload']), {'content_retained': False})

        # Window event projection file and payload retained.
        self.assertTrue((alice_events_dir / f"{ev_keep['id']}.json").exists())
        self.assertEqual(json.loads(self._event_row(ev_keep['id'])['payload']), ev_keep['payload'])

        # Non-private identity's event and projection file are untouched.
        self.assertTrue((bob_events_dir / f"{ev_bob['id']}.json").exists())
        self.assertEqual(json.loads(self._event_row(ev_bob['id'])['payload']), ev_bob['payload'])

        # Result contains metadata-only counts/flags (no strings or payloads).
        for value in result.values():
            self.assertIsInstance(value, (int, bool))

    def test_write_does_not_wait_for_prune_scan(self):
        import threading
        import time

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': 'stall check'}, 'bob', 'op-scan-stall', at=1.0,
            )
        _write_json(self.root / 'identities/alice/context/window.json', {'events': []})

        original = retention._owned_by_identity
        scanning = threading.Event()
        release = threading.Event()

        def slow_scan(*args, **kwargs):
            scanning.set()
            release.wait(5)
            return original(*args, **kwargs)

        outcome = {}

        def run_prune():
            outcome['result'] = retention.prune(self.service)

        with mock.patch.object(retention, '_owned_by_identity', slow_scan):
            worker = threading.Thread(target=run_prune)
            worker.start()
            try:
                self.assertTrue(scanning.wait(5), 'prune never reached its scan')
                started = time.monotonic()
                with dbs.transaction(self.root) as db:
                    dbs.put(db, 'markers', 'probe', {'ok': True})
                elapsed = time.monotonic() - started
            finally:
                release.set()
                worker.join(10)

        self.assertFalse(worker.is_alive())
        self.assertLess(elapsed, 0.2, f'synchronous write waited {elapsed:.3f}s for prune')
        self.assertEqual(outcome['result']['events_tombstoned'], 1)

    def test_apply_keeps_event_that_became_active_after_planning(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            ev = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': 'raced'}, 'bob', 'op-race', at=1.0,
            )
        _write_json(self.root / 'identities/alice/context/window.json', {'events': []})

        plan = retention._plan(self.root, set())
        self.assertEqual([item['id'] for item in plan['event_tombstones']], [ev['id']])

        # A delivery created between planning and apply must protect the event.
        with dbs.transaction(self.root) as db:
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('d_race', ev['id'], 'alice', 'sub', 'pending', None, None),
            )
        counts, _, _, active = retention._apply(self.root, plan, set())

        self.assertEqual(counts['events_tombstoned'], 0)
        self.assertIn(ev['id'], active)
        self.assertEqual(json.loads(self._event_row(ev['id'])['payload']), ev['payload'])

    def test_hourly_vacuum_requires_reclaimable_free_pages(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            dbs.put(db, 'identities', 'bob', _make_identity('bob', diagnostics=True))
            ev = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'bob', 'text': 'hello'}, 'bob', 'op-free-pages', at=10.0,
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_free_pages', ev['id'], 'bob', 'sub_bob', 'accepted',
                 dbs.canonical({'id': 'req_free_pages'}), None),
            )
        self.service['_last_nonprivate_vacuum_at'] = 0.0

        with mock.patch.object(retention, '_vacuum_and_checkpoint') as vacuum_mock:
            result = retention.prune(self.service, completed_requests={'req_free_pages'})

        self.assertEqual(result['delivery_requests_scrubbed'], 1)
        self.assertFalse(result['vacuumed'])
        vacuum_mock.assert_not_called()

    def test_nonprivate_prune_checkpoints_wal_without_vacuum(self):
        import time

        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            dbs.put(db, 'identities', 'bob', _make_identity('bob', diagnostics=True))
            ev = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'bob', 'text': 'hello'}, 'bob', 'op-nonpriv-1', at=10.0,
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_nonpriv', ev['id'], 'bob', 'sub_bob', 'accepted', dbs.canonical({'id': 'req_np_1'}), None),
            )
        self.service['_last_nonprivate_vacuum_at'] = time.monotonic()

        with mock.patch.object(retention, '_vacuum_and_checkpoint') as vacuum_mock:
            result = retention.prune(self.service, completed_requests={'req_np_1'})

        self.assertEqual(result['delivery_requests_scrubbed'], 1)
        self.assertFalse(result['vacuumed'])
        vacuum_mock.assert_not_called()

    def test_prunes_orphaned_ephemeral_sources_subscriptions_and_old_finished_timers(self):
        import time
        now = time.time()
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=True))
            dbs.put(db, 'ephemera', 'eph_stopped', {'id': 'eph_stopped', 'state': 'stopped'})
            dbs.put(db, 'ephemera', 'eph_done', {'id': 'eph_done', 'state': 'complete'})

            # 1. Recurring timer owned by stopped ephemeral -> disabled & its pending delivery cancelled.
            dbs.put(db, 'streams', 'wake.stopped', {'id': 'wake.stopped'})
            dbs.put(db, 'sources', 'wake_stopped', {
                'id': 'wake_stopped', 'kind': 'timer', 'every_seconds': 600,
                'owner': 'eph_stopped', 'stream': 'wake.stopped', 'enabled': True,
            })
            dbs.put(db, 'subscriptions', 'sub_wake_stopped', {
                'id': 'sub_wake_stopped', 'stream': 'wake.stopped', 'target': 'eph_stopped', 'enabled': True,
            })
            ev_wake = svc.publish_tx(
                db, 'wake.stopped', 'timer.due', {'instruction': 'wake'}, 'source:wake_stopped', 'op-wake', at=now - 10,
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_wake', ev_wake['id'], 'eph_stopped', 'sub_wake_stopped', 'pending', None,
                 'job is explicitly stopped; delivery retained'),
            )
            # Human message to stopped ephemeral remains pending in case it is resumed.
            ev_msg = svc.publish_tx(
                db, 'agent.messages', 'message.sent', {'to': 'eph_stopped', 'text': 'hi'}, 'alice', 'op-msg', at=now - 5,
            )
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_msg', ev_msg['id'], 'eph_stopped', 'messages.eph_stopped', 'pending', None,
                 'job is explicitly stopped; delivery retained'),
            )

            # 2. Source owned by stopped ephemeral whose stream has a live subscriber -> kept enabled.
            dbs.put(db, 'sources', 'shared_src', {
                'id': 'shared_src', 'kind': 'timer', 'every_seconds': 600,
                'owner': 'eph_stopped', 'stream': 'shared.stream', 'enabled': True,
            })
            dbs.put(db, 'subscriptions', 'sub_shared_alice', {
                'id': 'sub_shared_alice', 'stream': 'shared.stream', 'target': 'alice', 'enabled': True,
            })

            # 3. The expiry pass owns subscriptions and their deliveries.
            dbs.put(db, 'subscriptions', 'sub_done', {
                'id': 'sub_done', 'stream': 'agent.messages', 'target': 'eph_done', 'enabled': True,
            })
            db.execute(
                "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)",
                ('del_done', ev_msg['id'], 'eph_done', 'sub_done', 'pending', None, None),
            )

            # 4. Old finished one-shot timer (> 24h) -> disabled; recent finished one-shot timer (< 24h) -> kept.
            dbs.put(db, 'sources', 'old_oneshot', {
                'id': 'old_oneshot', 'kind': 'timer', 'at': '2026-12-01T00:00:00+00:00',
                'stream': 's.old', 'enabled': True,
            })
            dbs.put(db, 'cursors', 'old_oneshot', {'finished': True, 'next': now - 90000.0})
            dbs.put(db, 'sources', 'fresh_oneshot', {
                'id': 'fresh_oneshot', 'kind': 'timer', 'at': '2026-12-11T00:00:00+00:00',
                'stream': 's.fresh', 'enabled': True,
            })
            dbs.put(db, 'cursors', 'fresh_oneshot', {'finished': True, 'next': now - 600.0})

            dbs.put(db, 'sources', 'rescued', {
                'id': 'rescued', 'kind': 'timer', 'every_seconds': 600,
                'owner': 'eph_done', 'stream': 'late.stream', 'enabled': True,
            })

        plan = retention._plan(self.root, set())
        self.assertIn('rescued', plan['orphan_source_disables'])
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'subscriptions', 'late', {
                'id': 'late', 'stream': 'late.stream', 'target': 'alice', 'enabled': True,
            })
        result, *_ = retention._apply(self.root, plan, set())

        self.assertEqual(result['orphan_sources_disabled'], 2)
        self.assertNotIn('orphan_subscriptions_disabled', result)
        self.assertGreaterEqual(result['orphan_deliveries_cancelled'], 1)

        with contextlib.closing(dbs.connect(self.root)) as db:
            self.assertFalse(dbs.get(db, 'sources', 'wake_stopped')['enabled'])
            self.assertTrue(dbs.get(db, 'sources', 'shared_src')['enabled'])
            self.assertTrue(dbs.get(db, 'sources', 'rescued')['enabled'])
            self.assertFalse(dbs.get(db, 'sources', 'old_oneshot')['enabled'])
            self.assertTrue(dbs.get(db, 'sources', 'fresh_oneshot')['enabled'])
            self.assertTrue(dbs.get(db, 'subscriptions', 'sub_done')['enabled'])
            self.assertEqual(
                db.execute("SELECT status FROM deliveries WHERE id='del_wake'").fetchone()[0], 'cancelled',
            )
            self.assertEqual(
                db.execute("SELECT status FROM deliveries WHERE id='del_done'").fetchone()[0], 'pending',
            )
            self.assertEqual(
                db.execute("SELECT status FROM deliveries WHERE id='del_msg'").fetchone()[0], 'pending',
            )

    def test_private_outbound_mailbox_and_user_replies_retained_in_active_window(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'mailbox.dashboard-chat', {'id': 'mailbox.dashboard-chat'})
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            # 1. Old outbound reply before window.json floor -> MUST be tombstoned.
            old_reply = svc.publish_tx(
                db, 'mailbox.dashboard-chat', 'message.sent',
                {'to': 'mailbox:dashboard-chat', 'text': 'Old reply rolled out of window'},
                'alice', 'op-old-reply', at=10.0,
            )
            # 2. Active inbound user message in window.json -> establishes min_seq floor.
            inbound = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': 'Current user prompt', 'reply_via': 'mailbox:dashboard-chat'},
                'mailbox:dashboard-chat', 'op-in-1', at=20.0,
            )
            # 3. Just-sent outbound Hub reply & user.messages send (not yet in window.json, no delivery rows).
            fresh_hub = svc.publish_tx(
                db, 'mailbox.dashboard-chat', 'message.sent',
                {'to': 'mailbox:dashboard-chat', 'text': 'Fresh Hub reply', 'reply_to': inbound['id']},
                'alice', 'op-fresh-hub', at=30.0,
            )
            fresh_user = svc.publish_tx(
                db, 'user.messages', 'message.sent',
                {'to': 'user', 'text': 'Fresh proactive update'},
                'alice', 'op-fresh-user', at=35.0,
            )

        window = self.root / 'identities/alice/context/window.json'
        _write_json(window, {'events': [inbound['id']]})

        retention.prune(self.service, completed_requests=set())

        # Old reply outside the window is tombstoned; active inbound + fresh outbound replies remain intact.
        self.assertEqual(json.loads(self._event_row(old_reply['id'])['payload']), retention.TOMBSTONE)
        self.assertEqual(json.loads(self._event_row(inbound['id'])['payload'])['text'], 'Current user prompt')
        self.assertEqual(json.loads(self._event_row(fresh_hub['id'])['payload'])['text'], 'Fresh Hub reply')
        self.assertEqual(json.loads(self._event_row(fresh_user['id'])['payload'])['text'], 'Fresh proactive update')

        # Once the window advances past fresh_hub/fresh_user, they roll out and get tombstoned normally.
        with dbs.transaction(self.root) as db:
            later_in = svc.publish_tx(
                db, 'agent.messages', 'message.sent',
                {'to': 'alice', 'text': 'Later prompt', 'reply_via': 'mailbox:dashboard-chat'},
                'mailbox:dashboard-chat', 'op-in-2', at=50.0,
            )
        _write_json(window, {'events': [later_in['id']]})
        retention.prune(self.service, completed_requests=set())
        self.assertEqual(json.loads(self._event_row(fresh_hub['id'])['payload']), retention.TOMBSTONE)
        self.assertEqual(json.loads(self._event_row(fresh_user['id'])['payload']), retention.TOMBSTONE)
        self.assertEqual(json.loads(self._event_row(later_in['id'])['payload'])['text'], 'Later prompt')


    def test_compaction_is_idempotent(self):
        job = {
            'id': 'job_once',
            'state': 'complete',
            'result': {
                'status': {
                    'phase': 'done',
                    'revision': 2,
                    'requests': [{'state': 'complete'}, {'state': 'failed'}],
                    'instance': {'id': 'exec', 'state': 'done'},
                },
                'request': {
                    'id': 'req', 'state': 'done', 'created_at': 1,
                    'completed_at': 2, 'error': None, 'extra': 'trim',
                },
            },
        }
        self.assertTrue(retention._compact_ephemera(job))
        compacted = json.loads(json.dumps(job))
        self.assertFalse(retention._compact_ephemera(job))
        self.assertEqual(job, compacted)

    def test_plan_streams_ephemera_without_materializing_every_body(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'identities', 'alice', _make_identity('alice', diagnostics=False))
            dbs.put(db, 'ephemera', 'job_live', {
                'id': 'job_live', 'state': 'running', 'parent': 'alice',
                'origin': 'job_live', 'history': {'data': 'x' * 2_000_000},
            })
            dbs.put(db, 'ephemera', 'job_done', {
                'id': 'job_done', 'state': 'complete', 'parent': 'alice',
                'origin': 'job_done', 'history': {'data': 'y' * 2_000_000},
                'result': {'output': {'type': 'session.result', 'text': 'short'}},
            })

        real_objects = dbs.objects

        def guarded(db_, kind):
            self.assertNotEqual(kind, 'ephemera', 'plan must not materialize every ephemera body')
            return real_objects(db_, kind)

        with mock.patch.object(dbs, 'objects', side_effect=guarded):
            plan = retention._plan(self.root, set())

        self.assertEqual(plan['ephemera_updates'], [])
        self.assertEqual(plan['event_tombstones'], [])


if __name__ == '__main__':
    unittest.main()


def test_readers_do_not_create_missing_event_store(tmp_path):
    import sqlite3
    from cointos import checks
    for read in (checks._load_db_state, retention._connect_readonly):
        with mock.patch.object(Path, 'is_file', return_value=True):
            try:
                read(tmp_path)
            except sqlite3.OperationalError:
                pass
        assert not (tmp_path / 'events.sqlite3').exists()
