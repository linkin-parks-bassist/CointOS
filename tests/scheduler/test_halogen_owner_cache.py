"""Bounded LRU owner-cache behavior for the Halogen control frontend."""
import asyncio
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from cointos_scheduler import halogen_control


class FakeEngine:
    def __init__(self, ctx=1000, on_generate=None, on_release=None):
        self.info = {'ctx': ctx, 'version': 'generated'}
        self.slots = asyncio.Semaphore(1)
        self.handles = {}
        self.released = []
        self.current = []
        self.w = None
        self._on_generate = on_generate
        self._on_release = on_release

    async def _ensure(self):
        pass

    async def release(self, handle):
        if self._on_release is not None:
            await self._on_release(handle)
        self.released.append(handle)
        self.handles.pop(handle, None)

    async def generate(self, ids, maximum, stops, **kw):
        candidates = [self.current, *self.handles.values()]
        cached = max((len(t) for t in candidates if ids[:len(t)] == t), default=0)
        await kw['progress'].put({'cache': cached})
        await asyncio.sleep(0)
        if self._on_generate is not None:
            await self._on_generate(ids, maximum, kw)
        new = [999] if maximum else []
        self.current = [*ids, *new]
        self.handles[kw['keep']] = list(self.current)
        for token in new:
            yield token, None, None
        yield None, {
            'reason': 'eos' if maximum else 'length',
            'kept': len(self.current),
            'decode_ms': 1,
            'prefill_ms': 1,
        }, None


def install_fake(engine, **install_kw):
    routes = {}

    class App:
        def post(self, path):
            def register(fn):
                routes[path] = fn
                return fn
            return register

    class Request:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    api = SimpleNamespace(
        shield_messages=lambda msgs: msgs,
        shield_kwargs=lambda kw: kw,
        tokenize_offsets=lambda tok, prompt: ([10, 11], []),
        textify_pad_mentions=lambda tokens: (tokens, False),
        token_bytes=lambda tok, tid: b'x',
        _UNMARK_RE=None,
    )
    tokenizer = SimpleNamespace(
        eos_token_id=1,
        convert_tokens_to_ids=lambda _: 2,
        apply_chat_template=lambda msgs, **kw: 'rendered',
    )
    with (
        patch.object(halogen_control, 'sys', SimpleNamespace(modules={'__main__': api})),
        patch.dict('sys.modules', {'fastapi': SimpleNamespace(Request=Request)}),
    ):
        halogen_control.install(App(), tokenizer, engine, **install_kw)

    async def call(op, **body):
        return await routes['/control'](Request({'op': op, **body}))

    return call


class HalogenOwnerCacheTest(unittest.IsolatedAsyncioTestCase):
    async def _run_owner_turn(self, call, owner, tokens, lane=0, prompt_len=None):
        reply = await call('select', lane=lane, owner=owner)
        self.assertNotIn('error', reply)
        guard = len(tokens) - 4 if prompt_len is None else prompt_len
        r1 = await call('prefill', lane=lane, tokens=tokens[:guard], held=0, max_input_tokens=1024, keep_prefix=True)
        self.assertNotIn('error', r1)
        r2 = await call('prefill', lane=lane, tokens=tokens, held=guard, max_input_tokens=1024, keep_prefix=False)
        self.assertNotIn('error', r2)
        r3 = await call('think', lane=lane, tokens=tokens, held=len(tokens), max_new=1, max_input_tokens=1024)
        self.assertNotIn('error', r3)
        return r3['result']

    async def test_info_reports_a_retryable_error_while_engine_context_is_unknown(self):
        # A stalled engine can leave the cached info partial: the probe must fail
        # cleanly rather than raising KeyError and surfacing a 500.
        engine = FakeEngine()
        engine.info = {'version': 'generated'}
        call = install_fake(engine)
        reply = await call('info')
        self.assertNotIn('result', reply)
        self.assertIn('engine info unavailable', reply['error'])

    async def test_lru_order_and_prompt_plus_tail_release(self):
        engine = FakeEngine()
        call = install_fake(engine, max_owners=2)

        tokens_a = list(range(10, 30))
        tokens_b = list(range(100, 120))
        await self._run_owner_turn(call, 'client-a', tokens_a)
        handles_a = set(engine.handles)
        self.assertEqual(len(handles_a), 2)

        await self._run_owner_turn(call, 'client-b', tokens_b)
        handles_b = set(engine.handles) - handles_a
        self.assertEqual(len(handles_b), 2)
        self.assertEqual((await call('info'))['result']['owners'], ['client-a', 'client-b'])

        # Touch client-a so client-b becomes LRU; exact-prefix selection matches full tail.
        selected = await call('select', lane=0, owner='client-a', tokens=tokens_a + [999])
        self.assertEqual(selected['result']['tokens'], tokens_a + [999])
        self.assertEqual((await call('info'))['result']['owners'], ['client-b', 'client-a'])

        # Selecting client-c evicts LRU client-b and releases both its prompt and tail pins.
        selected_c = await call('select', lane=0, owner='client-c')
        self.assertEqual(selected_c['result']['tokens'], [])
        self.assertEqual((await call('info'))['result']['owners'], ['client-a', 'client-c'])
        self.assertTrue(handles_b.issubset(set(engine.released)))
        self.assertTrue(handles_a.issubset(set(engine.handles)))
        self.assertFalse(handles_b & set(engine.handles))

    async def test_reads_and_info_do_not_grow_cache(self):
        engine = FakeEngine()
        call = install_fake(engine, max_owners=2)

        self.assertEqual((await call('info'))['result']['owners'], [])
        self.assertEqual((await call('info'))['result']['owner_cache_limit'], 2)
        self.assertIsNone((await call('info'))['result']['owner_cache_token_limit'])
        rendered = await call('render', messages=[{'role': 'user', 'content': 'hi'}])
        self.assertEqual(rendered['result']['tokens'], [10, 11])
        self.assertEqual((await call('info'))['result']['owners'], [])

        await call('select', lane=0, owner='only-owner')
        await call('info')
        await call('render', messages=[{'role': 'user', 'content': 'again'}])
        self.assertEqual((await call('info'))['result']['owners'], ['only-owner'])

    async def test_active_owner_protection_multi_lane_and_inflight(self):
        entered = asyncio.Event()
        release_barrier = asyncio.Event()

        async def on_generate(ids, maximum, kw):
            if maximum:
                entered.set()
                await release_barrier.wait()

        engine = FakeEngine(on_generate=on_generate)
        call = install_fake(engine, max_owners=1)

        # Lane 0 activates owner-0, lane 1 activates owner-1: both are active so neither is evicted.
        await call('select', lane=0, owner='owner-0')
        await call('prefill', lane=0, tokens=[1, 2, 3, 4], held=0, max_input_tokens=64, keep_prefix=True)
        handles_0 = set(engine.handles)

        await call('select', lane=1, owner='owner-1')
        await call('prefill', lane=1, tokens=[5, 6, 7, 8], held=0, max_input_tokens=64, keep_prefix=True)
        handles_1 = set(engine.handles) - handles_0
        self.assertEqual((await call('info'))['result']['owners'], ['owner-0', 'owner-1'])
        self.assertTrue(handles_0.issubset(set(engine.handles)))
        self.assertTrue(handles_1.issubset(set(engine.handles)))

        # Start an in-flight think on lane 1; info must not mutate owners and barrier is always released.
        task = asyncio.create_task(
            call('think', lane=1, tokens=[5, 6, 7, 8], held=4, max_new=1, max_input_tokens=64)
        )
        try:
            await entered.wait()
            info_during = (await call('info'))['result']['owners']
            self.assertEqual(info_during, ['owner-0', 'owner-1'])
        finally:
            release_barrier.set()
            reply = await task
        self.assertNotIn('error', reply)

        # Lane 0 switches to owner-2: owner-0 is no longer active and is evicted; lane 1's owner-1 stays.
        await call('select', lane=0, owner='owner-2')
        self.assertEqual((await call('info'))['result']['owners'], ['owner-1', 'owner-2'])
        self.assertTrue(handles_0.issubset(set(engine.released)))
        self.assertFalse(handles_0 & set(engine.handles))

    async def test_returning_evicted_owner_rebuilds_transparently_with_prompt_guard(self):
        engine = FakeEngine()
        call = install_fake(engine, max_owners=2)

        tokens_a = list(range(50))
        await self._run_owner_turn(call, 'client-a', tokens_a, prompt_len=32)
        await self._run_owner_turn(call, 'client-b', list(range(100, 120)))
        await self._run_owner_turn(call, 'client-c', list(range(200, 220)))
        self.assertNotIn('client-a', (await call('info'))['result']['owners'])

        # client-a returns: cache miss returns empty selection, no resume gate, rebuilds normally.
        sel = await call('select', lane=0, owner='client-a', tokens=tokens_a)
        self.assertEqual(sel['result']['tokens'], [])
        await self._run_owner_turn(call, 'client-a', tokens_a, prompt_len=32)

        # prompt_guard still selects safe prompt prefix when tail changes.
        following = tokens_a[:46] + [777, 778, 779, 780]
        sel2 = await call('select', lane=0, owner='client-a', tokens=following)
        self.assertEqual(sel2['result']['tokens'], tokens_a[:32])

    async def test_bounded_token_budget_evicts_lru_and_protects_active(self):
        engine = FakeEngine()
        call = install_fake(engine, max_owners=10, max_tokens=150)

        # owner-a: 60 tokens + 60 prompt_tokens = 120 tokens
        await call('select', lane=0, owner='owner-a')
        await call('prefill', lane=0, tokens=list(range(60)), held=0, max_input_tokens=1024, keep_prefix=True)
        handles_a = set(engine.handles)

        # owner-b: 50 tokens + 50 prompt_tokens = 100 tokens -> total 220 > 150 -> evicts owner-a
        await call('select', lane=0, owner='owner-b')
        await call('prefill', lane=0, tokens=list(range(100, 150)), held=0, max_input_tokens=1024, keep_prefix=True)
        self.assertEqual((await call('info'))['result']['owners'], ['owner-b'])
        self.assertTrue(handles_a.issubset(set(engine.released)))

        # Active owner-b can exceed max_tokens on its own without self-eviction.
        reply = await call('prefill', lane=0, tokens=list(range(100, 260)), held=50, max_input_tokens=1024, keep_prefix=False)
        self.assertNotIn('error', reply)
        self.assertEqual((await call('info'))['result']['owners'], ['owner-b'])

    async def test_env_config_exited_clients_bounded_and_namespace_release_isolation(self):
        engine = FakeEngine()
        with patch.dict(os.environ, {'HALOGEN_CONTROL_MAX_OWNERS': '4'}, clear=False):
            call = install_fake(engine)

        # Simulate many ephemeral UUID clients under ns1 plus one retained ns2 client.
        await self._run_owner_turn(call, 'ns2:client:keep', list(range(10, 22)))
        handles_ns2 = set(engine.handles)
        for idx in range(12):
            await self._run_owner_turn(call, f'ns1:client:uuid-{idx}', list(range(100 + idx, 112 + idx)))
            # Keep ns2:client:keep warm periodically so it stays resident alongside ns1 clients.
            if idx % 2 == 1:
                await call('select', lane=0, owner='ns2:client:keep')
            owners_now = (await call('info'))['result']['owners']
            self.assertLessEqual(len(owners_now), 4)
            self.assertLessEqual(len(engine.handles), 8)

        owners_before = (await call('info'))['result']['owners']
        self.assertIn('ns2:client:keep', owners_before)
        ns1_owners = [o for o in owners_before if o.startswith('ns1:client:')]
        self.assertTrue(ns1_owners)

        # Namespace release removes only ns1 owners and preserves ns2 owner and its handles.
        await call('release_residents', owners=ns1_owners)
        self.assertEqual((await call('info'))['result']['owners'], ['ns2:client:keep'])
        self.assertEqual(set(engine.handles), handles_ns2)

    async def test_eviction_release_failure_preserves_handles_and_releases_later_victims(self):
        fail_next = False
        failed_handles = []

        async def on_release(handle):
            nonlocal fail_next
            if fail_next:
                fail_next = False
                failed_handles.append(handle)
                raise RuntimeError('transient release failure')

        engine = FakeEngine(on_release=on_release)
        call = install_fake(engine, max_owners=10, max_tokens=150)

        # Populate two resident victims under the 150-token budget (73 + 73 = 146 <= 150).
        await self._run_owner_turn(call, 'victim-a', list(range(40)), prompt_len=32)
        handles_a = set(engine.handles)
        self.assertEqual(len(handles_a), 2)

        await self._run_owner_turn(call, 'victim-b', list(range(100, 140)), prompt_len=32)
        handles_b = set(engine.handles) - handles_a
        self.assertEqual(len(handles_b), 2)
        self.assertEqual((await call('info'))['result']['owners'], ['victim-a', 'victim-b'])

        # Decode for active-c with 100 prompt tokens: both old victims must be evicted.
        # Fail only the first release attempt (victim-a's first handle); later releases succeed.
        sel_c = await call('select', lane=0, owner='active-c')
        self.assertNotIn('error', sel_c)
        tokens_c = list(range(200, 300))
        fail_next = True
        reply = await call('think', lane=0, tokens=tokens_c, held=0, max_new=1, max_input_tokens=1024)
        self.assertNotIn('error', reply)
        self.assertTrue(reply['result']['tokens'])
        tokens_c += reply['result']['tokens']
        self.assertEqual((await call('info'))['result']['cache_cleanup_errors'], 1)
        self.assertEqual(len(failed_handles), 1)
        failed_handle = failed_handles[0]
        self.assertIn(failed_handle, handles_a)

        # Later victim (victim-b) was still released and removed; victim-a retains only its failed pin.
        self.assertTrue(handles_b.issubset(set(engine.released)))
        self.assertFalse(handles_b & set(engine.handles))
        self.assertIn(failed_handle, engine.handles)
        self.assertNotIn(failed_handle, engine.released)
        self.assertTrue((handles_a - {failed_handle}).issubset(set(engine.released)))
        self.assertEqual((await call('info'))['result']['owners'], ['victim-a', 'active-c'])
        handles_c = set(engine.handles) - {failed_handle}
        self.assertEqual(len(handles_c), 1)

        # A subsequent operation transparently retries the failed handle even under budget limits.
        sel_retry = await call('select', lane=0, owner='active-c', tokens=tokens_c)
        self.assertNotIn('error', sel_retry)
        self.assertEqual(sel_retry['result']['tokens'], tokens_c)
        self.assertEqual((await call('info'))['result']['owners'], ['active-c'])
        self.assertTrue((handles_a | handles_b).issubset(set(engine.released)))
        self.assertEqual(set(engine.handles), handles_c)
        self.assertEqual(len(engine.released), len(set(engine.released)))

    async def test_stall_evicts_lru_owners_until_engine_admits_request(self):
        unblock = asyncio.Event()
        wait_for_free = False
        target_handles = 0

        class BlockingPoolEngine(FakeEngine):
            async def release(self, handle):
                await super().release(handle)
                if wait_for_free and len(self.handles) <= target_handles:
                    unblock.set()

            async def generate(self, ids, maximum, stops, **kw):
                if wait_for_free:
                    await unblock.wait()
                async for item in super().generate(ids, maximum, stops, **kw):
                    yield item

        engine = BlockingPoolEngine()
        call = install_fake(engine, max_owners=10, stall_evict_seconds=0.02)

        await self._run_owner_turn(call, 'client-a', list(range(10, 30)))
        handles_a = set(engine.handles)
        await self._run_owner_turn(call, 'client-b', list(range(100, 120)))
        handles_b = set(engine.handles) - handles_a
        await self._run_owner_turn(call, 'client-c', list(range(200, 220)))
        handles_c = set(engine.handles) - handles_a - handles_b
        self.assertEqual((await call('info'))['result']['owners'], ['client-a', 'client-b', 'client-c'])

        # Simulate KV-pool fragmentation requiring client-a and client-b to retire before client-d is admitted.
        await call('select', lane=0, owner='client-d')
        wait_for_free = True
        target_handles = len(handles_c)
        reply = await call('prefill', lane=0, tokens=list(range(300, 320)), held=0, max_input_tokens=1024)
        self.assertNotIn('error', reply)
        self.assertTrue(handles_a.issubset(set(engine.released)))
        self.assertTrue(handles_b.issubset(set(engine.released)))
        self.assertTrue(handles_c.issubset(set(engine.handles)))
        self.assertEqual((await call('info'))['result']['owners'], ['client-c', 'client-d'])

    async def test_admitted_slow_generation_does_not_trigger_stall_eviction(self):
        evicted = asyncio.Event()

        async def observe_release(handle):
            if handle in handles_a:
                evicted.set()

        engine = FakeEngine()
        stall = 0.002
        call = install_fake(engine, max_owners=10, stall_evict_seconds=stall)

        async def slow_after_progress(ids, maximum, kw):
            # Keep only B stalled, for three eviction periods after admission.
            async with asyncio.timeout(1):
                while not kw['progress'].empty():
                    await asyncio.sleep(0)
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(evicted.wait(), 3 * stall)

        await self._run_owner_turn(call, 'client-a', list(range(10, 30)))
        handles_a = set(engine.handles)
        engine._on_release = observe_release
        engine._on_generate = slow_after_progress
        await call('select', lane=0, owner='client-b')
        reply = await call('prefill', lane=0, tokens=list(range(100, 120)), held=0, max_input_tokens=1024)
        self.assertNotIn('error', reply)
        self.assertEqual((await call('info'))['result']['owners'], ['client-a', 'client-b'])
        self.assertTrue(handles_a.issubset(set(engine.handles)))

    async def test_stall_eviction_skips_failed_victim_and_evicts_next(self):
        unblock = asyncio.Event()
        wait_for_free = False
        fail_handles = set()

        class PartiallyFailingPoolEngine(FakeEngine):
            async def release(self, handle):
                if handle in fail_handles:
                    raise RuntimeError('transient release failure')
                await super().release(handle)
                if wait_for_free and not (handles_b & set(self.handles)):
                    unblock.set()

            async def generate(self, ids, maximum, stops, **kw):
                if wait_for_free:
                    await unblock.wait()
                async for item in super().generate(ids, maximum, stops, **kw):
                    yield item

        engine = PartiallyFailingPoolEngine()
        call = install_fake(engine, max_owners=10, stall_evict_seconds=0.02)

        await self._run_owner_turn(call, 'client-a', list(range(10, 30)))
        handles_a = set(engine.handles)
        await self._run_owner_turn(call, 'client-b', list(range(100, 120)))
        handles_b = set(engine.handles) - handles_a

        fail_handles.update(handles_a)
        await call('select', lane=0, owner='client-c')
        wait_for_free = True
        reply = await call('prefill', lane=0, tokens=list(range(200, 220)), held=0, max_input_tokens=1024)
        self.assertNotIn('error', reply)
        self.assertTrue(handles_b.issubset(set(engine.released)))
        self.assertGreaterEqual((await call('info'))['result']['cache_cleanup_errors'], 1)
        self.assertNotIn('client-b', (await call('info'))['result']['owners'])

    async def test_stall_unpinned_owner_resumes_warm_if_engine_kept_region_or_falls_back_on_eviction(self):
        unblock = asyncio.Event()
        wait_for_free = False
        unpinned_regions = []

        class SoftCachePoolEngine(FakeEngine):
            async def release(self, handle):
                tokens = self.handles.get(handle)
                if tokens:
                    unpinned_regions.append(list(tokens))
                await super().release(handle)
                if wait_for_free and not self.handles:
                    unblock.set()

            async def generate(self, ids, maximum, stops, **kw):
                if wait_for_free:
                    await unblock.wait()
                candidates = [self.current, *self.handles.values(), *unpinned_regions]
                cached = max((len(t) for t in candidates if ids[:len(t)] == t), default=0)
                await kw['progress'].put({'cache': cached})
                await asyncio.sleep(0)
                if kw.get('ctl', {}).get('stop'):
                    yield None, {'reason': 'cancelled', 'kept': 0, 'decode_ms': 0, 'prefill_ms': 0}, None
                    return
                new = [999] if maximum else []
                self.current = [*ids, *new]
                self.handles[kw['keep']] = list(self.current)
                for token in new:
                    yield token, None, None
                yield None, {
                    'reason': 'eos' if maximum else 'length',
                    'kept': len(self.current),
                    'decode_ms': 1,
                    'prefill_ms': 1,
                }, None

        engine = SoftCachePoolEngine()
        call = install_fake(engine, max_owners=10, stall_evict_seconds=0.02)

        tokens_a = list(range(10, 40))
        await self._run_owner_turn(call, 'client-a', tokens_a)
        handles_a = set(engine.handles)
        full_a = tokens_a + [999]

        # Stall on client-b unpins client-a's handles, but Halogen keeps client-a's region unpinned.
        await call('select', lane=0, owner='client-b')
        wait_for_free = True
        reply_b = await call('prefill', lane=0, tokens=list(range(200, 220)), held=0, max_input_tokens=1024)
        self.assertNotIn('error', reply_b)
        self.assertTrue(handles_a.issubset(set(engine.released)))
        self.assertEqual((await call('info'))['result']['owners'], ['client-b'])

        # client-a returns: select restores its soft prefix and prefill gets a warm cache hit.
        extended_a = full_a + [500, 501, 502]
        sel_a = await call('select', lane=0, owner='client-a', tokens=extended_a)
        self.assertEqual(sel_a['result']['tokens'], full_a)
        prefill_a = await call(
            'prefill', lane=0, tokens=extended_a, held=len(full_a), max_input_tokens=16, keep_prefix=False
        )
        self.assertNotIn('error', prefill_a)
        self.assertEqual(prefill_a['result']['cache_tokens'], len(full_a))
        self.assertEqual(prefill_a['result']['prefill_tokens'], 3)

        # Now unpin client-a again, and this time Halogen actually evicts its unpinned KV region.
        wait_for_free = False
        await call('select', lane=0, owner='client-c')
        unblock.clear()
        # Clear client-b first so only client-a is pinned before stalling client-c.
        await call('release_residents', owners=['client-b'])
        wait_for_free = True
        reply_c = await call('prefill', lane=0, tokens=list(range(300, 320)), held=0, max_input_tokens=1024)
        self.assertNotIn('error', reply_c)
        unpinned_regions.clear()
        engine.current = []

        # client-a returns after Halogen evicted the region: lost: guard triggers clean rebuild.
        extended_a2 = extended_a + [503, 504]
        sel_a2 = await call('select', lane=0, owner='client-a', tokens=extended_a2)
        self.assertEqual(sel_a2['result']['tokens'], extended_a)
        wait_for_free = False
        prefill_lost = await call(
            'prefill', lane=0, tokens=extended_a2, held=len(extended_a), max_input_tokens=16, keep_prefix=False
        )
        self.assertIn('error', prefill_lost)
        self.assertTrue(prefill_lost['error'].startswith('lost:'))
        # Explicit release_residents also clears any soft entry.
        await call('release_residents', owners=['client-a'])
        sel_after = await call('select', lane=0, owner='client-a', tokens=extended_a2)
        self.assertEqual(sel_after['result']['tokens'], [])


class ControlAccessLog(unittest.TestCase):
    def test_only_successful_control_posts_are_quiet(self):
        for method, path, status, keep in [
            ('POST', '/control', 200, False),
            ('POST', '/control', 500, True),
            ('POST', '/control', 401, True),
            ('GET', '/control', 200, True),
            ('POST', '/v1/chat/completions', 200, True),
        ]:
            record = SimpleNamespace(args=('localhost', method, path, '1.1', status))
            self.assertEqual(halogen_control._keep_access_record(record), keep)
        self.assertTrue(halogen_control._keep_access_record(SimpleNamespace(args=())))
