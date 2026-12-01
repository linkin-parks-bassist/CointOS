"""Tests for proactive turn-yield context flush & rollover policy (context_reset_threshold)."""
import json
import tempfile
import unittest
from pathlib import Path

from agent_events import context, lifecycle, storage as dbs
from agent_runtime import context as runtime_context


class ContextRolloverTests(unittest.IsolatedAsyncioTestCase):
    def test_validate_context_reset_threshold(self):
        self.assertEqual(context.validate_context_reset_threshold(0.75), 0.75)
        for bad in (0, 0.0, 1, 1.0, -0.2, 1.5, '0.75', True):
            with self.assertRaises(ValueError):
                context.validate_context_reset_threshold(bad)

    async def test_flush_then_rollover_above_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            work = Path(tmp) / 'work'
            work.mkdir()
            id_dir = root / 'identities' / 'coin'
            id_dir.mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am').mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am' / 'i.md').write_text('You are coin.\n')
            (id_dir / 'agent.json').write_text(json.dumps({
                'compaction': False,
                'context_reset_threshold': 0.75,
                'startup_knowledge': ['where/am/i.md'],
            }))

            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': str(work), 'allowed_providers': ['local']})
                dbs.put(db, 'identities', 'coin', {
                    'id': 'coin', 'state': 'active', 'instance': 'inst_old', 'station': 'st',
                    'backend': 'local', 'backend_location': 'local', 'compaction': False,
                    'definition': {},
                })
                dbs.put(db, 'actors', 'inst_old', {'execution': 'inst_old', 'identity': 'coin', 'ephemeral': False})

            service = {'root': root, 'config': {}, 'url': 'http://127.0.0.1:4222'}
            calls = []
            tokens_used = [50000]  # 50k / 100k = 50% (below 75%)

            async def fake_api(_svc, path, body=None):
                calls.append((path, body))
                if path == 'instances/inst_old/status':
                    return {'requests': [{'id': 'req_1', 'state': 'complete'}]}
                if path == 'metrics':
                    return {'instances': {'inst_old': {'tokens': {'latest': {'total_tokens': tokens_used[0]}}}}}
                if path == 'backends':
                    return {'local': {'location': 'local', 'context': 100000}}
                return {'ok': True}

            def fake_binding(_svc, st, _inst, _kn, lineage=None):
                return dict(st)

            def fake_exec(_svc, key):
                return 'inst_new'

            # 1. Below threshold (50%) -> no flush
            r1 = await lifecycle.maybe_rollover_context(service, 'inst_old', 'req_1', fake_api, fake_binding, fake_exec)
            self.assertIsNone(r1)

            # 2. Above threshold (80% >= 75%) -> queues pre-reset flush turn
            tokens_used[0] = 80000
            r2 = await lifecycle.maybe_rollover_context(service, 'inst_old', 'req_2', fake_api, fake_binding, fake_exec)
            self.assertEqual(r2['action'], 'flush_queued')
            flush_id = r2['flush_request']
            flush_calls = [b for p, b in calls if p == 'instances/inst_old/inputs' and b['id'] == flush_id]
            self.assertEqual(len(flush_calls), 1)
            flush_body = flush_calls[0]
            self.assertEqual(flush_body['mode'], 'queue')
            flush_ctx = flush_body['context']
            self.assertEqual(flush_ctx['version'], 1)
            self.assertEqual(flush_ctx['history'], [])
            self.assertEqual(flush_ctx['wake'], '')
            self.assertNotIn('messages', flush_ctx)
            self.assertFalse(flush_ctx['preserve_native_history'])
            self.assertEqual(flush_ctx['continuation_seconds'], context.DEFAULT_CONTINUATION_SECONDS)

            # Verify runtime episode continuation keeps the exact KV-cache prefix for the flush turn.
            anchor_req = {
                'id': 'delivery_anchor',
                'text': 'Event 1',
                'context': {
                    'version': 1,
                    'instructions': flush_ctx['instructions'],
                    'history': [{'role': 'user', 'content': 'Prior event summary'}],
                    'wake': '',
                    'preserve_native_history': False,
                    'continuation_seconds': context.DEFAULT_CONTINUATION_SECONDS,
                },
            }
            native_body_before = {
                'messages': [
                    {'role': 'system', 'content': 'Harness system'},
                    {'role': 'user', 'content': 'Event 1'},
                    {'role': 'assistant', 'content': 'Handled event 1.'},
                ]
            }
            native_body_flush = {
                'messages': native_body_before['messages'] + [{'role': 'user', 'content': flush_body['text']}]
            }
            selected = runtime_context.continuation_request(
                {'id': flush_id, 'text': flush_body['text'], 'context': flush_ctx},
                anchor_req,
                last_completed_at=1000.0,
                now=1001.0,
            )
            self.assertIs(selected, anchor_req)
            proj_before = runtime_context.project(native_body_before, anchor_req)
            proj_flush = runtime_context.project(native_body_flush, selected)
            self.assertEqual(
                proj_flush['messages'][:len(proj_before['messages'])],
                proj_before['messages'],
            )
            self.assertEqual(proj_flush['messages'][-1], {'role': 'user', 'content': flush_body['text']})

            # 3. Flush turn completes -> creates inst_new, rebinds identity, retires inst_old, clears state
            r3 = await lifecycle.maybe_rollover_context(service, 'inst_old', flush_id, fake_api, fake_binding, fake_exec)
            self.assertEqual(r3, {'action': 'rolled_over', 'previous': 'inst_old', 'execution': 'inst_new'})
            with dbs.transaction(root) as db:
                ident = dbs.require(db, 'identities', 'coin')
                self.assertEqual(ident['instance'], 'inst_new')
                self.assertFalse(ident['compaction'])
                self.assertIsNone(dbs.get(db, 'context_resets', 'coin'))
            self.assertTrue(any(p == 'instances' and b['id'] == 'inst_new' and b['compaction'] is False for p, b in calls))
            self.assertTrue(any(p == 'instances/inst_old/stop' for p, _ in calls))

    async def test_flush_preserves_native_history_when_continuation_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            work = Path(tmp) / 'work'
            work.mkdir()
            id_dir = root / 'identities' / 'coin'
            id_dir.mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am').mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am' / 'i.md').write_text('You are coin.\n')
            (id_dir / 'agent.json').write_text(json.dumps({
                'compaction': False,
                'continuation_seconds': 0,
                'context_reset_threshold': 0.75,
                'startup_knowledge': ['where/am/i.md'],
            }))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': str(work), 'allowed_providers': ['local']})
                dbs.put(db, 'identities', 'coin', {
                    'id': 'coin', 'state': 'active', 'instance': 'inst_old', 'station': 'st',
                    'backend': 'local', 'backend_location': 'local', 'compaction': False,
                    'definition': {},
                })
                dbs.put(db, 'actors', 'inst_old', {'execution': 'inst_old', 'identity': 'coin', 'ephemeral': False})

            service = {'root': root, 'config': {}, 'url': 'http://127.0.0.1:4222'}
            calls = []

            async def fake_api(_svc, path, body=None):
                calls.append((path, body))
                if path == 'instances/inst_old/status':
                    return {'requests': [{'id': 'req_1', 'state': 'complete'}]}
                if path == 'metrics':
                    return {'instances': {'inst_old': {'tokens': {'latest': {'total_tokens': 80000}}}}}
                if path == 'backends':
                    return {'local': {'location': 'local', 'context': 100000}}
                return {'ok': True}

            r = await lifecycle.maybe_rollover_context(service, 'inst_old', 'req_1', fake_api, lambda _s, st, _i, _k, lineage=None: dict(st), lambda _s, _k: 'inst_new')
            self.assertEqual(r['action'], 'flush_queued')
            flush_ctx = [b['context'] for p, b in calls if p == 'instances/inst_old/inputs'][0]
            self.assertTrue(flush_ctx['preserve_native_history'])
            self.assertEqual(flush_ctx['continuation_seconds'], 0)


if __name__ == '__main__':
    unittest.main()
