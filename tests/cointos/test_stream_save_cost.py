"""Unchanged and subscriberless streams must not reconcile every stored job."""
import contextlib
import tempfile
import unittest
from unittest.mock import patch

from cointos import service, storage as dbs


class StreamSaveCost(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='stream-save-cost-')
        self.addCleanup(self.temporary.cleanup)
        self.root = dbs.initialize(self.temporary.name)
        self.state = {'root': self.root}

    def test_subscriberless_stream_creation_does_not_scan_jobs(self):
        for stream in (
            {'id': 'system.health.probe'},
            {'id': 'private.lifecycle', 'system': True},
            {'id': 'system.tools', 'system': True, 'public_metadata': True},
        ):
            with self.subTest(stream=stream), patch.object(
                    service, 'ensure_system_subscriptions',
                    side_effect=AssertionError('unexpected global reconciliation')):
                self.assertEqual(service.save_object(self.state, 'streams', stream), stream)
            with contextlib.closing(dbs.connect(self.root)) as db:
                self.assertEqual(dbs.require(db, 'streams', stream['id']), stream)

    def test_identical_stream_retry_neither_writes_nor_reconciles(self):
        for stream in (
            {'id': 'system.health.probe'},
            {'id': 'system.public', 'system': True, 'public_metadata': True},
        ):
            with dbs.transaction(self.root) as db:
                dbs.put(db, 'streams', stream['id'], stream)
            with self.subTest(stream=stream), patch.object(
                    dbs, 'put', side_effect=AssertionError('unexpected rewrite')), patch.object(
                    service, 'ensure_system_subscriptions',
                    side_effect=AssertionError('unexpected global reconciliation')):
                self.assertEqual(service.save_object(self.state, 'streams', stream), stream)

    def test_conflicting_retry_still_rejected(self):
        with dbs.transaction(self.root) as db:
            dbs.put(db, 'streams', 'existing', {'id': 'existing'})
        with self.assertRaisesRegex(ValueError, 'different settings'):
            service.save_object(self.state, 'streams', {'id': 'existing', 'system': True})

    def test_new_public_system_stream_still_reconciles(self):
        stream = {'id': 'system.public', 'system': True, 'public_metadata': True}
        with patch.object(service, 'ensure_system_subscriptions') as reconcile:
            self.assertEqual(service.save_object(self.state, 'streams', stream), stream)
            reconcile.assert_called_once()
