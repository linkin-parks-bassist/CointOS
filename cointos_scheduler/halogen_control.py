"""Bounded token control for the independent Halogen inference service.

All conversation data is volatile. Attention KV stays in the engine pool; its
retained cache copies recurrent state. No checkpoint or request recording is used.
"""
import asyncio
import base64
from collections import OrderedDict
import json
import logging
import os
import secrets
import sys
import time

# Conservative cache-only default for volatile Python owner metadata.
# Bounds exited-client retention without imposing a job/session limit.
DEFAULT_MAX_OWNERS = 64
# If the engine sends no progress/token within this window, it is likely
# waiting for a pinned KV handle retirement; evict LRU owners to unblock it.
DEFAULT_STALL_EVICT_SECONDS = 5.0
DEFAULT_STALL_RETRY_SECONDS = 1.0


def _positive_int(value, name, default=None):
    if value is None or value == '':
        return default
    if isinstance(value, bool):
        raise ValueError(f'{name} must be >= 1')
    parsed = int(value)
    if parsed < 1:
        raise ValueError(f'{name} must be >= 1')
    return parsed


def _positive_float(value, name, default=None):
    if value is None or value == '':
        return default
    if isinstance(value, bool):
        raise ValueError(f'{name} must be > 0')
    parsed = float(value)
    if parsed <= 0:
        raise ValueError(f'{name} must be > 0')
    return parsed


def render(api, tok, body):
    """Render a conversation whose message text stays text.

    Chat markers written inside messages or tool output (a file quoting
    `<|im_end|>`, an engine error naming `<|image_pad|>`) must not become control
    tokens: the engine refuses an uncovered image pad, and a forged turn marker
    rewrites the conversation. The pinned frontend's own chat path shields them;
    this applies the same shielding, tokenization and pad textification.
    """
    kw = dict(body.get('chat_template_kwargs') or {})
    if body.get('tools'):
        kw['tools'] = body['tools']
    continuation = body.get('continue_final_message', False)
    prompt = tok.apply_chat_template(api.shield_messages(body['messages']), tokenize=False,
        add_generation_prompt=body.get('add_generation_prompt', not continuation),
        continue_final_message=continuation, **api.shield_kwargs(kw))
    tokens, _ = api.tokenize_offsets(tok, prompt)
    tokens = api.textify_pad_mentions(list(tokens))[0]
    if api._UNMARK_RE is not None:
        prompt = api._UNMARK_RE.sub(lambda m: api._UNMARK[m.group(0)], prompt)
    return {'prompt': prompt, 'tokens': tokens}


def _keep_access_record(record):
    """Quiet routine control requests without hiding HTTP failures."""
    args = record.args
    return not (isinstance(args, tuple) and len(args) == 5
                and args[1:3] == ('POST', '/control') and args[4] == 200)


def install(app, tok, engine, max_owners=None, max_tokens=None, stall_evict_seconds=None):
    # The pinned frontend runs as __main__ and calls install() after
    # client_markers_setup(); its helpers own marker shielding for this tokenizer.
    api = sys.modules['__main__']
    if not all(hasattr(api, name) for name in
               ('shield_messages', 'shield_kwargs', 'tokenize_offsets', 'textify_pad_mentions', 'token_bytes')):
        raise RuntimeError('Pinned Halogen frontend lacks client-marker shielding')
    from fastapi import Request  # present only inside the pinned frontend image
    if os.environ.get('HALOGEN_ACCESS_LOG', '').strip().lower() in ('', 'quiet'):
        logging.getLogger('uvicorn.access').addFilter(_keep_access_record)
    owner_limit = _positive_int(
        os.environ.get('HALOGEN_CONTROL_MAX_OWNERS') if max_owners is None else max_owners,
        'max_owners',
        DEFAULT_MAX_OWNERS,
    )
    token_limit = _positive_int(
        os.environ.get('HALOGEN_CONTROL_MAX_TOKENS') if max_tokens is None else max_tokens,
        'max_tokens',
        None,
    )
    stall_evict = _positive_float(
        os.environ.get('HALOGEN_CONTROL_STALL_EVICT_SECONDS') if stall_evict_seconds is None else stall_evict_seconds,
        'stall_evict_seconds',
        DEFAULT_STALL_EVICT_SECONDS,
    )
    owners = OrderedDict()
    # Token prefixes of owners whose hard KV pins were released during a
    # pre-admission stall. Halogen may retain their unpinned KV region in its
    # prompt cache; keeping the prefix lets the returning owner probe warm reuse
    # and fall back cleanly via the existing `lost:` guard if Halogen evicted it.
    soft_owners = OrderedDict()
    active = {}
    gate = asyncio.Lock()
    epoch = secrets.token_hex(16)
    cleanup_errors = 0
    control_operation = {}

    def owner_tokens(state):
        return len(state.get('tokens', ())) + len(state.get('prompt_tokens', ()))

    async def release_state(state):
        if not state:
            return
        first_error = None
        for field in ('handle', 'prompt_handle'):
            handle = state.get(field)
            if handle:
                try:
                    await engine.release(handle)
                except Exception as error:
                    if first_error is None:
                        first_error = error
                else:
                    state[field] = None
        if first_error is not None:
            raise first_error

    async def release_owner(owner):
        soft_owners.pop(owner, None)
        state = owners.get(owner)
        if state is None:
            return
        state['tokens'] = []
        state.pop('prompt_tokens', None)
        state['releasing'] = True
        await release_state(state)
        owners.pop(owner, None)

    async def evict_owners(protected=()):
        nonlocal cleanup_errors
        pinned = set(active.values())
        pinned.update(protected)
        live_owners = 0
        total_tokens = 0
        for state in owners.values():
            if not state.get('releasing'):
                live_owners += 1
                if token_limit is not None:
                    total_tokens += owner_tokens(state)
        for candidate in list(owners):
            if candidate in pinned:
                continue
            state = owners.get(candidate)
            if state is None:
                continue
            retrying = bool(state.get('releasing'))
            if not retrying:
                if live_owners <= owner_limit and (token_limit is None or total_tokens <= token_limit):
                    continue
                live_owners -= 1
                if token_limit is not None:
                    total_tokens -= owner_tokens(state)
            try:
                await release_owner(candidate)
            except Exception:
                # Housekeeping cannot discard a successfully accepted generation.
                cleanup_errors += 1

    async def operate(body, emit=None):
        op = body['op']
        if op == 'info':
            await engine._ensure()
            if engine.info.get('ctx') is None:
                # A failed capability probe can leave info partial. Say so instead of
                # turning the probe itself into a 500 that reads as a control fault.
                return {'error': 'engine info unavailable: the engine has not answered a capability probe'}
            return {'result': {'protocol': 1, 'epoch': epoch,
                'version': engine.info.get('version'), 'token_stream': True, 'prefill_stream': True,
                'prompt_guard':True, 'context': engine.info['ctx'],
                'resident_state_bytes': max(1, engine.info.get('cache_mb', 58)) * 1024**2,
                'owners':list(owners),'cache_cleanup_errors':cleanup_errors,
                'control_operation': ({'op':control_operation['op'], 'phase':control_operation['phase'],
                    'age_seconds':time.monotonic()-control_operation['started']} if control_operation else None),
                'owner_cache_limit':owner_limit,'owner_cache_token_limit':token_limit, 'experimental_cache_switch': True}}
        async with gate:
            control_operation.update(op=op,phase='dispatch',started=time.monotonic())
            try:
                if op == 'health':
                    return {'result': {'ok': True}}
                if op == 'render':
                    return {'result': render(api, tok, body)}
                if op == 'select':
                    owner = body['owner']
                    active[body['lane']] = owner
                    state = owners.get(owner)
                    if state is None:
                        soft = soft_owners.pop(owner, None)
                        state = {'tokens': soft['tokens'] if soft else [], 'handle': None}
                        if soft and soft.get('prompt_tokens'):
                            state['prompt_tokens'] = soft['prompt_tokens']
                        owners[owner] = state
                    else:
                        soft_owners.pop(owner, None)
                        owners.move_to_end(owner)
                        if state.get('releasing'):
                            await release_state(state)
                            state.pop('releasing', None)
                    await evict_owners(protected=(owner,))
                    selected = state['tokens']
                    if 'tokens' in body:
                        target = body['tokens']
                        candidates = (selected, state.get('prompt_tokens', []))
                        selected = max((ids for ids in candidates if ids == target[:len(ids)]), key=len, default=[])
                        if not selected and (state.get('tokens') or state.get('prompt_tokens') or state.get('handle') or state.get('prompt_handle')):
                            # Prompt diverged from both retained pins: release stale KV handles now
                            # instead of keeping the old prompt_handle pinned until the next prompt_guard.
                            state['tokens'] = []
                            state.pop('prompt_tokens', None)
                            state['releasing'] = True
                            await release_state(state)
                            state.pop('releasing', None)
                    return {'result': {'tokens': selected}}
                if op == 'release_residents':
                    released_owners = set(body['owners'])
                    for lane, current in list(active.items()):
                        if current in released_owners:
                            active.pop(lane, None)
                    first_error = None
                    for owner in body['owners']:
                        try:
                            await release_owner(owner)
                        except Exception as error:
                            if first_error is None:
                                first_error = error
                    if first_error is not None:
                        raise first_error
                    return {'result': {}}
                if op not in ('prefill', 'think'):
                    raise ValueError('unsupported control operation')
                lane_owner = active[body['lane']]
                state = owners[lane_owner]
                owners.move_to_end(lane_owner)
                ids = body['tokens']
                if len(ids)>engine.info['ctx'] or (op=='think' and len(ids)>=engine.info['ctx']):
                    return {'error':'context_length_exceeded: native context is full'}
                held = body.get('held', 0)
                if held and (len(state['tokens']) < held or state['tokens'][:held] != ids[:held]):
                    return {'error': 'lost: retained token history changed'}
                sampling = body.get('sampling') or {}
                temp = sampling.get('temperature', 0)
                sample = (temp, sampling.get('top_k', 20), sampling.get('top_p', .95),
                          sampling.get('min_p', 0), sampling.get('seed', secrets.randbits(31))) if temp > 0 else None
                penalty = ''
                pp, fp = sampling.get('presence_penalty', 0), sampling.get('frequency_penalty', 0)
                if pp or fp:
                    penalty += f' PENALTY {pp} {fp}'
                rp = sampling.get('repeat_penalty', sampling.get('repetition_penalty', 1))
                if rp != 1:
                    penalty += f' REPEAT {rp}'
                progress = asyncio.Queue()
                ctl = {}
                lost = False
                cache_seen = None
                # Keep the prompt boundary independently of the generated tail:
                # a re-rendered reply can invalidate the latter on the next call.
                handle_field = 'prompt_handle' if op == 'prefill' and body.get('keep_prefix',True) else 'handle'
                old_handle = state.get(handle_field)
                next_handle = secrets.randbits(62) + 1
                released = False
                admitted = False
                attempted_evictions = set()
                eviction_exhausted = False
                async def evict_one_for_room():
                    nonlocal cleanup_errors
                    # Prefer LRU-oldest non-pinned owners; if all other owners are
                    # bound to idle lanes, fall back to evicting the LRU-oldest other
                    # owner so Halogen can admit the blocked request.
                    pinned = set(active.values()) | {lane_owner}
                    for excluded in (pinned, {lane_owner}):
                        for candidate in list(owners):
                            if candidate in excluded or candidate in attempted_evictions:
                                continue
                            attempted_evictions.add(candidate)
                            for lane, current in list(active.items()):
                                if lane != body['lane'] and current == candidate:
                                    active.pop(lane, None)
                            snapshot = owners.get(candidate)
                            soft_entry = None
                            if snapshot and not snapshot.get('releasing') and (
                                snapshot.get('tokens') or snapshot.get('prompt_tokens')
                            ):
                                soft_entry = {
                                    'tokens': list(snapshot.get('tokens', ())),
                                    'prompt_tokens': list(snapshot.get('prompt_tokens', ())),
                                }
                            try:
                                await release_owner(candidate)
                            except Exception:
                                cleanup_errors += 1
                            else:
                                if soft_entry is not None:
                                    soft_owners[candidate] = soft_entry
                                    soft_owners.move_to_end(candidate)
                                    while len(soft_owners) > owner_limit:
                                        soft_owners.popitem(last=False)
                            return True
                    # Last resort: release this owner's non-resumed pin if it holds
                    # a second handle (e.g. tail handle during prompt prefill).
                    other_field = 'handle' if handle_field == 'prompt_handle' else 'prompt_handle'
                    other_handle = state.get(other_field)
                    if other_handle and other_handle != old_handle and other_field not in attempted_evictions:
                        attempted_evictions.add(other_field)
                        try:
                            await engine.release(other_handle)
                        except Exception:
                            cleanup_errors += 1
                        else:
                            state[other_field] = None
                            if other_field == 'prompt_handle':
                                state.pop('prompt_tokens', None)
                        return True
                    return False
                async def watch():
                    nonlocal admitted, eviction_exhausted, lost, cache_seen, released
                    last_tokens = last_ms = 0
                    wait_timeout = stall_evict
                    retry_timeout = min(DEFAULT_STALL_RETRY_SECONDS, stall_evict)
                    while True:
                        if admitted or eviction_exhausted:
                            event = await progress.get()
                        else:
                            try:
                                event = await asyncio.wait_for(progress.get(), timeout=wait_timeout)
                            except asyncio.TimeoutError:
                                if admitted:
                                    continue
                                if await evict_one_for_room():
                                    wait_timeout = retry_timeout
                                else:
                                    eviction_exhausted = True
                                continue
                        admitted = True
                        cache_seen = event['cache']
                        # A retained-cache miss may replay a bounded tail. Do not
                        # discard a 44k prefix merely because its latest 64 tokens
                        # were not pinned by the engine's kept-state budget.
                        if max(0, held - event['cache']) > body['max_input_tokens']:
                            lost = True
                            ctl['stop'] = True
                            if 'req' in ctl and engine.w is not None:
                                engine.w.write(f"X {ctl['req']}\n".encode())
                                await engine.w.drain()
                        elif old_handle and not released:
                            # The request now owns the active KV region. Retire its
                            # previous pin before committing the replacement tail.
                            await engine.release(old_handle)
                            released = True
                        if emit is not None and op in ('prefill', 'think') and not lost:
                            position, ms = event.get('processed'), event.get('time_ms')
                            if type(position) is int and type(ms) is int:
                                tokens = position - cache_seen
                                dtok = tokens - last_tokens
                                dms = ms - last_ms
                                if dtok > 0 and dms > 0:
                                    frame = {
                                        'prefill_tokens': dtok,
                                        'position': position,
                                        'total': len(ids),
                                    }
                                    # Skip noisy rate updates on tiny trailing slivers of large batches.
                                    if last_tokens == 0 or dtok >= 128 or tokens < 256:
                                        frame['prefill_seconds'] = dms / 1000.0
                                        frame['prefill_reading'] = 1000 * dtok / dms
                                    emit({'stream': frame})
                                    last_tokens, last_ms = tokens, ms
                control_operation['phase']='waiting_slot'
                await engine.slots.acquire()
                control_operation['phase']='generating'
                watcher = asyncio.create_task(watch())
                new, done = [], None
                started = time.monotonic()
                try:
                    async for tid, result, lp in engine.generate(ids,
                            min(body.get('max_new', 0),engine.info['ctx']-len(ids)), sorted({tok.eos_token_id, tok.convert_tokens_to_ids('<|im_end|>')}),
                            drafter=1, sample=sample, penalty=penalty,
                            keep=next_handle, keep_end=op == 'think',
                            progress=progress, ctl=ctl):
                        admitted = True
                        if tid is not None:
                            new.append(tid)
                            if emit is not None and op == 'think':
                                emit({'stream': {'tokens': [tid], 'pieces':
                                    base64.b64encode(api.token_bytes(tok, tid)).decode('ascii')}})
                        if result is not None:
                            done = result
                finally:
                    control_operation['phase']='releasing'
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                    engine.slots.release()
                    if old_handle and not released:
                        await engine.release(old_handle)
                    # Older native DONE receipts omit kept; we must still release
                    # the requested handle later, even if keeping was refused.
                    state[handle_field] = next_handle if done else None
                if lost:
                    state['tokens'] = []
                    return {'error': f'lost: engine retained {cache_seen} of {held} prefix tokens'}
                if done is None or done.get('reason') not in ('length', 'eos', 'stop'):
                    state['tokens'] = []
                    raise RuntimeError(f'incomplete native step: {done}')
                if op == 'prefill':
                    new = []  # GEN 0 returns a preview without an accepted decode token.
                state['tokens'] = ids + new
                if handle_field == 'prompt_handle':state['prompt_tokens'] = ids
                await evict_owners(protected=(lane_owner,))
                speculation = {}
                timing_helper = getattr(api, 'timings_of', None)
                if 'rounds' in done and callable(timing_helper):
                    timings = timing_helper(done, engine.info)
                    if 'draft_n' in timings and 'draft_n_accepted' in timings:
                        speculation = {'draft_rounds': done['rounds'],
                            'draft_tokens': timings['draft_n'],
                            'draft_accepted_tokens': timings['draft_n_accepted']}
                return {'result': {'tokens': new, 'held': len(state['tokens']),
                    'done': done['reason'] != 'length',
                    'generation_seconds': done['decode_ms'] / 1000,
                    'prefill_seconds': done['prefill_ms'] / 1000,
                    'prefill_tokens': max(0, len(ids) - (cache_seen or 0)),
                    'cache_tokens': cache_seen or 0,
                    'kept_tokens': done.get('kept'),
                    'call_seconds': time.monotonic() - started, **speculation}}
            except Exception as error:
                return {'error': f'{type(error).__name__}: {error}'}
            finally:
                control_operation.clear()

    @app.post('/control')
    async def control(request: Request):
        body = await request.json()
        if body.get('op') not in ('think', 'prefill') or not body.get('stream'):
            return await operate(body)
        from fastapi.responses import StreamingResponse

        async def events():
            queue = asyncio.Queue()

            async def produce():
                try:
                    queue.put_nowait(await operate(body, queue.put_nowait))
                except Exception as error:
                    queue.put_nowait({'error': f'{type(error).__name__}: {error}'})
                finally:
                    queue.put_nowait(None)

            # Drain the bounded native step even if the HTTP reader disconnects.
            # The operation retains the gate and slot until its terminal event.
            producer = asyncio.create_task(produce())
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        break
                    yield (json.dumps(event) + '\n').encode()
            finally:
                await asyncio.shield(producer)

        return StreamingResponse(events(), media_type='application/x-ndjson')
