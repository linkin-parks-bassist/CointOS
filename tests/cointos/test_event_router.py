"""Tests for sparse async EventRouter, indexed subscription lookup, strict lifecycle routing, and zombie retirement."""
import asyncio
import contextlib
from pathlib import Path
import tempfile
import unittest

from cointos import expiry, external_sessions, retention, service, storage as dbs
from cointos.router import EventRouter


class EventRouterTests(unittest.TestCase):
    def test_targeted_wakeups_never_broadcast_to_unrelated_waiters(self):
        async def run():
            router = EventRouter()
            with (
                router.subscribe(recipients=['alice']) as w_alice,
                router.subscribe(recipients=['bob']) as w_bob,
                router.subscribe(streams=['work.outlook.inbox']) as w_mail,
                router.subscribe(streams=['other.stream']) as w_other,
                router.subscribe(wildcard=True) as w_wild,
            ):
                # 1. Direct message to alice wakes alice + wildcard, NOT bob or mail or other.
                router.notify({'stream': 'agent.messages', 'payload': {'to': 'alice', 'text': 'hi'}})
                self.assertTrue(w_alice.is_set())
                self.assertTrue(w_wild.is_set())
                self.assertFalse(w_bob.is_set())
                self.assertFalse(w_mail.is_set())
                self.assertFalse(w_other.is_set())

                w_alice.clear()
                w_wild.clear()

                # 2. Event on work.outlook.inbox wakes mail + wildcard, NOT alice/bob/other.
                router.notify({'stream': 'work.outlook.inbox', 'payload': {'subject': 'ping'}})
                self.assertTrue(w_mail.is_set())
                self.assertTrue(w_wild.is_set())
                self.assertFalse(w_alice.is_set())
                self.assertFalse(w_bob.is_set())
                self.assertFalse(w_other.is_set())

                w_mail.clear()
                w_wild.clear()

                # 3. Shutdown broadcast (event=None) wakes every waiter.
                router.notify(None)
                self.assertTrue(all(w.is_set() for w in (w_alice, w_bob, w_mail, w_other, w_wild)))

            # Exiting context managers must prune empty buckets (no memory leaks).
            self.assertEqual(router.stats()['stream_buckets'], 0)
            self.assertEqual(router.stats()['recipient_buckets'], 0)
            self.assertEqual(router.stats()['wildcard_waiters'], 0)

        asyncio.run(run())

    def test_publish_tx_enforces_strict_lifecycle_parent_ownership_and_indexed_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'identities', 'parent_a', {'id': 'parent_a', 'state': 'active', 'definition': {}})
                dbs.put(db, 'identities', 'stranger_b', {'id': 'stranger_b', 'state': 'active', 'definition': {}})
                dbs.put(db, 'ephemera', 'child_1', {'id': 'child_1', 'parent': 'parent_a', 'state': 'running'})
                dbs.put(db, 'streams', 'agent.lifecycle.child_1', {'id': 'agent.lifecycle.child_1'})
                # Legitimate parent subscription
                dbs.put(db, 'subscriptions', 'job.lifecycle.child_1', {
                    'id': 'job.lifecycle.child_1', 'stream': 'agent.lifecycle.child_1', 'target': 'parent_a',
                })
                # Misconfigured/stale subscription targeting an unrelated identity
                dbs.put(db, 'subscriptions', 'stale.stranger', {
                    'id': 'stale.stranger', 'stream': 'agent.lifecycle.child_1', 'target': 'stranger_b',
                })
                # Disabled subscription must be skipped by indexed lookup
                dbs.put(db, 'subscriptions', 'disabled.sub', {
                    'id': 'disabled.sub', 'stream': 'agent.lifecycle.child_1', 'target': 'parent_a', 'enabled': False,
                })

                ev = service.publish_tx(
                    db, 'agent.lifecycle.child_1', 'ephemeral.complete',
                    {'job': 'child_1', 'parent': 'parent_a', 'state': 'complete'},
                    'runtime', 'op-lc-strict',
                )
                targets = [
                    r['target']
                    for r in db.execute('SELECT target FROM deliveries WHERE event=?', (ev['id'],)).fetchall()
                ]
                self.assertEqual(targets, ['parent_a'])

    def test_retention_and_disconnect_retire_parent_targeted_ephemeral_zombie_subscriptions(self):
        import time
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            svc = {'root': root, 'url': 'http://127.0.0.1:4222', 'config': {}}
            with dbs.transaction(root) as db:
                dbs.put(db, 'identities', 'alice', {'id': 'alice', 'state': 'active', 'definition': {}})
                dbs.put(db, 'ephemera', 'eph_done', {
                    'id': 'eph_done', 'parent': 'alice', 'state': 'complete', 'completed_at': now - 90000.0,
                })
                dbs.put(db, 'ephemera', 'eph_recent', {
                    'id': 'eph_recent', 'parent': 'alice', 'state': 'complete', 'completed_at': now - 600.0,
                })
                dbs.put(db, 'ephemera', 'eph_pending_lc', {
                    'id': 'eph_pending_lc', 'parent': 'alice', 'state': 'complete', 'completed_at': now - 90000.0,
                })
                dbs.put(db, 'streams', 'agent.lifecycle.eph_done', {'id': 'agent.lifecycle.eph_done'})
                dbs.put(db, 'streams', 'agent.lifecycle.eph_pending_lc', {'id': 'agent.lifecycle.eph_pending_lc'})
                # All three zombie patterns (> 24h old) whose target is the parent ('alice'), not the ephemeral!
                dbs.put(db, 'subscriptions', 'messages.eph_done', {
                    'id': 'messages.eph_done', 'stream': 'agent.messages', 'target': 'alice', 'execution': 'eph_done',
                })
                dbs.put(db, 'subscriptions', 'exhaustion.eph_done', {
                    'id': 'exhaustion.eph_done', 'stream': 'agent.lifecycle', 'target': 'alice',
                    'equals': {'payload.job': 'eph_done', 'payload.kind': 'ephemeral'},
                })
                dbs.put(db, 'subscriptions', 'job.lifecycle.eph_done', {
                    'id': 'job.lifecycle.eph_done', 'stream': 'agent.lifecycle.eph_done', 'target': 'alice',
                })
                # Recently completed ephemeral (< 24h) MUST keep messages.* enabled so it can be awoken by messages!
                dbs.put(db, 'subscriptions', 'messages.eph_recent', {
                    'id': 'messages.eph_recent', 'stream': 'agent.messages', 'target': 'alice', 'execution': 'eph_recent',
                })
                # Lifecycle subscription with an undelivered pending completion must NOT be retired yet!
                dbs.put(db, 'subscriptions', 'job.lifecycle.eph_pending_lc', {
                    'id': 'job.lifecycle.eph_pending_lc', 'stream': 'agent.lifecycle.eph_pending_lc', 'target': 'alice',
                })
                ev = service.publish_tx(
                    db, 'agent.lifecycle.eph_pending_lc', 'ephemeral.complete',
                    {'job': 'eph_pending_lc', 'parent': 'alice', 'state': 'complete'},
                    'runtime', 'op-pending-lc',
                )
                self.assertIsNotNone(ev)

            res = retention.prune(svc, completed_requests=set())
            self.assertNotIn('orphan_subscriptions_disabled', res)
            async def runtime(_,action,body):
                return [] if action=='expiry/recent' else {'done':True}
            self.assertEqual(asyncio.run(expiry.prune(svc,runtime,now)), 1)
            with contextlib.closing(dbs.connect(root)) as db:
                self.assertIsNone(dbs.get(db, 'subscriptions', 'messages.eph_done'))
                self.assertIsNone(dbs.get(db, 'subscriptions', 'exhaustion.eph_done'))
                self.assertIsNone(dbs.get(db, 'subscriptions', 'job.lifecycle.eph_done'))
                self.assertTrue(dbs.get(db, 'subscriptions', 'messages.eph_recent').get('enabled', True))
                self.assertTrue(dbs.get(db, 'subscriptions', 'job.lifecycle.eph_pending_lc').get('enabled', True))

            # External session disconnect also retires messages./exhaustion./job.lifecycle. subscriptions
            reg = external_sessions.register(svc, {'id': 'ses_disc', 'directory': tmp, 'client': 'opencode'}, lambda *a: 'tok')
            ext_id = reg['id']
            with dbs.transaction(root) as db:
                dbs.put(db, 'subscriptions', 'messages.' + ext_id, {
                    'id': 'messages.' + ext_id, 'stream': 'agent.messages', 'target': '__interactive__',
                })
                dbs.put(db, 'subscriptions', 'exhaustion.' + ext_id, {
                    'id': 'exhaustion.' + ext_id, 'stream': 'agent.lifecycle', 'target': '__interactive__',
                })
                dbs.put(db, 'subscriptions', 'job.lifecycle.' + ext_id, {
                    'id': 'job.lifecycle.' + ext_id, 'stream': 'agent.lifecycle.' + ext_id, 'target': '__interactive__',
                })
            external_sessions.disconnect(svc, ext_id)
            with contextlib.closing(dbs.connect(root)) as db:
                for prefix in ('messages.', 'exhaustion.', 'job.lifecycle.'):
                    self.assertFalse(dbs.get(db, 'subscriptions', prefix + ext_id)['enabled'])


if __name__ == '__main__':
    unittest.main()
