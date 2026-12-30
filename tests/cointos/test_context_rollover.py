"""Tests for proactive turn-yield context flush & rollover policy (context_reset_threshold)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cointos import context, context_control, storage as dbs
from cointos_scheduler import context as runtime_context


class ContextRolloverTests(unittest.IsolatedAsyncioTestCase):
    async def check_native_usage(self, native, *, output=8192, scheduler_used=83469, busy=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            with dbs.transaction(root) as db:
                dbs.put(db, 'stations', 'st', {'id': 'st', 'directory': tmp})
                dbs.put(db, 'identities', 'coin', {
                    'id': 'coin', 'state': 'active', 'instance': 'old', 'station': 'st',
                    'backend': 'local', 'compaction': False, 'definition': {},
                })
                dbs.put(db, 'actors', 'old', {'identity': 'coin'})
            calls = []
            async def api(_service, path, body=None):
                calls.append((path, body))
                if path == 'instances/old/status':
                    return {'requests': [{'state': 'running'}] if busy else []}
                if path == 'metrics':
                    return {'instances': {'old': {'tokens': {'latest': {'total_tokens': scheduler_used}}}}}
                if path == 'telemetry':
                    return {'instances': {'old': native, 'other': {'last_cache_tokens': 131072}}}
                if path == 'backends':
                    return {'local': {'context': 131072, 'output': output}}
                return {}
            service = {'root': root, 'config': {}}
            with patch.object(context, 'configuration', return_value=({'context_reset_threshold': 0.65}, 'instructions')):
                result = await context_control.advance(
                    service, 'old', 'native_yield', api,
                    lambda *args, **kwargs: {}, lambda *args: 'new',
                )
            return result, calls

    async def test_native_usage_crosses_threshold_without_scheduler_receipt(self):
        result, _ = await self.check_native_usage({'last_cache_tokens': 90000, 'last_prefill_tokens': 4096})
        self.assertEqual(result['action'], 'flush_queued')

    async def test_output_reservation_is_a_separate_safety_ceiling(self):
        result, _ = await self.check_native_usage({}, scheduler_used=119000)
        self.assertEqual(result['action'], 'rolled_over')
        result, calls = await self.check_native_usage({}, output=0, scheduler_used=119000)
        self.assertEqual(result['action'], 'flush_queued')
        body = next(body for path, body in calls if path.endswith('/inputs'))
        self.assertIn('/131072 tokens', body['text'])
        result, _ = await self.check_native_usage({})
        self.assertIsNone(result)  # Usage display still agrees with OpenCode.

    async def test_near_budget_native_prompt_rolls_without_impossible_flush(self):
        result, calls = await self.check_native_usage({'last_cache_tokens': 122880, 'last_prefill_tokens': 4096})
        self.assertEqual(result['action'], 'rolled_over')
        self.assertTrue(any(path == 'instances/new/inputs' for path, _ in calls))

    async def test_busy_agent_is_asked_to_yield_before_the_hard_ceiling(self):
        result, calls = await self.check_native_usage(
            {'active': True, 'last_cache_tokens': 90000}, busy=True)
        self.assertEqual(result['action'], 'yield_requested')
        notice = next(body for path, body in calls if path.endswith('/inputs'))
        self.assertEqual(notice['mode'], 'inject')
        self.assertTrue(notice['text'].startswith('Context usage reached '))
        self.assertIn('save durable facts', notice['text'])
        self.assertIn('refresh_context', notice['text'])
        # A second sweep in a busy scheduler without live native activity still
        # asks for a yield rather than waiting forever for an idle turn.
        result, _ = await self.check_native_usage({}, busy=True, scheduler_used=90000)
        self.assertEqual(result['action'], 'yield_requested')

    async def test_busy_agent_below_threshold_is_not_interrupted(self):
        result, calls = await self.check_native_usage({}, busy=True, scheduler_used=80000)
        self.assertIsNone(result)
        self.assertFalse(any(path.endswith('/inputs') for path, _ in calls))

    async def test_request_mode_last_usage_drives_the_yield(self):
        result, _ = await self.check_native_usage({'last_total_tokens': 90000}, busy=True)
        self.assertEqual(result['action'], 'yield_requested')

    async def test_near_ceiling_busy_agent_is_told_to_stop_tools(self):
        result, calls = await self.check_native_usage(
            {'active': True, 'last_cache_tokens': 122880, 'last_prefill_tokens': 4096}, busy=True)
        self.assertEqual(result['action'], 'yield_requested')
        notice = next(body for path, body in calls if path.endswith('/inputs'))
        self.assertTrue(notice['text'].startswith('You’re close to the hard context limit. '))
        self.assertIn('Do not start another tool call', notice['text'])

    async def test_pressure_notice_is_rate_limited_then_flushes_after_yield(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = dbs.initialize(Path(tmp))
            work = Path(tmp) / 'work'
            work.mkdir()
            id_dir = root / 'identities' / 'coin'
            id_dir.mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am').mkdir(parents=True)
            (id_dir / '.knowledge' / 'where' / 'am' / 'i.md').write_text('You are coin.\n')
            (id_dir / 'agent.json').write_text(json.dumps({
                'compaction': False, 'context_reset_threshold': 0.65,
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
            state = {'busy': True, 'used': 70000}
            async def fake_api(_svc, path, body=None):
                calls.append((path, body))
                if path == 'instances/inst_old/status':
                    return {'requests': [{'id': 'req', 'state': 'running'}] if state['busy'] else []}
                if path == 'telemetry':
                    return {'instances': {'inst_old': {'last_total_tokens': state['used']}}}
                if path == 'metrics':
                    return {'instances': {'inst_old': {'tokens': {'latest': {'total_tokens': state['used']}}}}}
                if path == 'backends':
                    return {'local': {'location': 'local', 'context': 100000, 'output': 8192}}
                if path == 'instances/inst_new/status' and not any(p == 'instances' for p, _ in calls):
                    raise ValueError('HTTP 404: missing')
                return {'ok': True}
            binding = lambda _s, st, _i, _k, lineage=None: dict(st)
            execute = lambda _s, _k: 'inst_new'
            first = await context_control.advance(service, 'inst_old', 'pressure_1', fake_api, binding, execute)
            self.assertEqual(first['action'], 'yield_requested')
            notices = [b for p, b in calls if p == 'instances/inst_old/inputs']
            self.assertEqual(len(notices), 1)
            # A sweep inside the repeat window must not queue another notice.
            second = await context_control.advance(service, 'inst_old', 'pressure_2', fake_api, binding, execute)
            self.assertIsNone(second)
            self.assertEqual(len([b for p, b in calls if p == 'instances/inst_old/inputs']), 1)
            # The agent yielded; the same high usage now queues the flush turn.
            state['busy'] = False
            third = await context_control.advance(service, 'inst_old', 'pressure_3', fake_api, binding, execute)
            self.assertEqual(third['action'], 'rolled_over')
            with dbs.transaction(root) as db:
                reset = dbs.require(db, 'context_controls', 'coin')
            self.assertEqual(reset['state'], 'complete')

    async def test_telemetry_is_scoped_to_owner_and_scheduler_remains_fallback(self):
        result, _ = await self.check_native_usage({}, scheduler_used=1000)
        self.assertIsNone(result)
        result, _ = await self.check_native_usage({}, scheduler_used=90000)
        self.assertEqual(result['action'], 'flush_queued')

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
                if path == 'instances/inst_new/status' and not any(p == 'instances' for p, _ in calls):
                    raise ValueError('HTTP 404: missing')
                return {'ok': True}

            def fake_binding(_svc, st, _inst, _kn, lineage=None):
                return dict(st)

            def fake_exec(_svc, key):
                return 'inst_new'

            # 1. Below threshold (50%) -> no flush
            r1 = await context_control.advance(service, 'inst_old', 'req_1', fake_api, fake_binding, fake_exec)
            self.assertIsNone(r1)

            # 2. Above threshold (80% >= 75%) -> queues pre-reset flush turn
            tokens_used[0] = 80000
            r2 = await context_control.advance(service, 'inst_old', 'req_2', fake_api, fake_binding, fake_exec)
            self.assertEqual(r2['action'], 'flush_queued')
            flush_id = r2['flush_request']
            flush_calls = [b for p, b in calls if p == 'instances/inst_old/inputs' and b['id'] == flush_id]
            self.assertEqual(len(flush_calls), 1)
            flush_body = flush_calls[0]
            self.assertEqual(flush_body['mode'], 'queue')
            self.assertNotIn('context', flush_body)  # Native input appends without rebuilding the episode.

            # 3. Flush turn completes -> creates inst_new, rebinds identity, retires inst_old, clears state
            r3 = await context_control.advance(service, 'inst_old', flush_id, fake_api, fake_binding, fake_exec)
            self.assertEqual(r3, {'action': 'rolled_over', 'previous': 'inst_old', 'execution': 'inst_new'})
            with dbs.transaction(root) as db:
                ident = dbs.require(db, 'identities', 'coin')
                self.assertEqual(ident['instance'], 'inst_new')
                self.assertFalse(ident['compaction'])
                self.assertEqual(dbs.require(db, 'context_controls', 'coin')['state'], 'complete')
            self.assertTrue(any(p == 'instances' and b['id'] == 'inst_new' and b['compaction'] is False for p, b in calls))
            self.assertTrue(any(p == 'instances/inst_old/stop' for p, _ in calls))



if __name__ == '__main__':
    unittest.main()
