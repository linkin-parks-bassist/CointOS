"""Tests for targeted SQLite record queries that avoid full-table JSON scans."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos_scheduler import privacy, store


class StoreTargetedQueryTests(unittest.TestCase):
    def test_instance_requests_and_inference_by_state_filter_in_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db, 'requests', 'r1', {'id': 'r1', 'instance': 'a', 'state': 'queued', 'text': 'hello'})
                store.put(db, 'requests', 'r2', {'id': 'r2', 'instance': 'a', 'state': 'complete', 'text': 'old'})
                store.put(db, 'requests', 'r3', {'id': 'r3', 'instance': 'b', 'state': 'queued', 'text': 'other'})
                store.put(db, 'inference', 'i1', {'id': 'i1', 'instance': 'a', 'state': 'running'})
                store.put(db, 'inference', 'i2', {'id': 'i2', 'instance': 'a', 'state': 'complete', 'native': {'raw': 1}})

            with store.connect(root) as db:
                self.assertEqual([r['id'] for r in store.instance_requests(db, 'a')], ['r1', 'r2'])
                self.assertEqual([r['id'] for r in store.instance_requests(db, 'a', states=('queued', 'running'))], ['r1'])
                self.assertEqual(store.instance_requests(db, 'a', states=()), [])
                self.assertEqual([r['id'] for r in store.inference_by_state(db, 'running')], ['i1'])

    def test_scrub_completed_uses_targeted_sql_without_all_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = store.initialize(Path(tmp))
            with store.transaction(root) as db:
                store.put(db, 'instances', 'priv1', {
                    'id': 'priv1', 'privacy': {'diagnostics': False, 'completed_turns': 'retain'},
                })
                store.put(db, 'context_episodes', 'priv1', {'request': 'req_anchor'})
                store.put(db, 'requests', 'req_anchor', {
                    'id': 'req_anchor', 'instance': 'priv1', 'state': 'complete',
                    'text': 'keep-anchor', 'context': {'k': 1}, 'history': ['drop-history'],
                })
                store.put(db, 'requests', 'req_old', {
                    'id': 'req_old', 'instance': 'priv1', 'state': 'complete',
                    'text': 'drop-secret', 'context': {'k': 2}, 'history': ['drop'],
                })
                store.put(db, 'requests', 'req_other', {
                    'id': 'req_other', 'instance': 'pub1', 'state': 'complete',
                    'text': 'untouched',
                })
                store.put(db, 'inference', 'inf1', {
                    'id': 'inf1', 'instance': 'priv1', 'state': 'complete', 'native': {'secret': True},
                })
                store.put(db, 'inference', 'inf_other', {
                    'id': 'inf_other', 'instance': 'pub1', 'state': 'complete', 'native': {'keep': True},
                })

            with patch.object(store, 'all_records', side_effect=AssertionError('must not scan all_records')):
                privacy.scrub_completed(root, 'priv1')

            with store.connect(root) as db:
                anchor = store.require(db, 'requests', 'req_anchor')
                self.assertEqual(anchor['text'], 'keep-anchor')
                self.assertNotIn('history', anchor)
                self.assertTrue(anchor['content_retained'])

                old = store.require(db, 'requests', 'req_old')
                self.assertNotIn('text', old)
                self.assertNotIn('context', old)
                self.assertNotIn('history', old)
                self.assertFalse(old['content_retained'])

                self.assertEqual(store.require(db, 'requests', 'req_other')['text'], 'untouched')
                self.assertNotIn('native', store.require(db, 'inference', 'inf1'))
                self.assertEqual(store.require(db, 'inference', 'inf_other')['native'], {'keep': True})


if __name__ == '__main__':
    unittest.main()
