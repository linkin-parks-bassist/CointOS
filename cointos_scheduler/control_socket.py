"""Native Gufo control adapter extracted from CointOS's safe-step contract.

Uses an explicitly configured, independently owned control socket. It never
launches/kills engines or selects/releases another runtime's owner namespace.
"""
import base64
import contextvars
import codecs
import json
from pathlib import Path
import socket
import os
import hashlib
import shutil
import uuid
import time
from . import chat, reasoning, store, throughput


# A step runs in asyncio.to_thread. Attribute only numeric control timings
# to its request, including time waiting for the engine to accept a call.
step_observation = contextvars.ContextVar('step_observation', default=None)


def call(config, op, *, on_frame=None, **body):
    observation = step_observation.get()
    if observation is None:
        return _call(config, op, on_frame=on_frame, **body)
    start = time.monotonic()
    observation['stage'] = op
    try:
        return _call(config, op, on_frame=on_frame, **body)
    finally:
        timing = observation['timing']
        timing[op] = timing.get(op, 0.0) + time.monotonic() - start
        observation['stage'] = 'processing'


def _call(config, op, *, on_frame=None, **body):
    if config.get('url'):
        from .native_http import call as http_call
        return http_call(config, op, on_frame=on_frame, **body)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(config.get('timeout') or 300)
        connection.connect(str(Path(config['socket']).expanduser()))
        connection.sendall(json.dumps({'op': op, **body}).encode() + b'\n')
        streamed = []
        with connection.makefile('rb') as response:
            for line in response:
                message = json.loads(line)
                if 'stream' in message:
                    frame = message['stream']
                    tokens = frame.get('tokens')
                    if not isinstance(tokens, list) or not tokens or any(type(t) is not int for t in tokens):
                        raise RuntimeError('invalid native token frame')
                    piece_bytes = base64.b64decode(frame['pieces'], validate=True)
                    streamed.extend(tokens)
                    throughput.observe(len(tokens))
                    if on_frame is not None:
                        on_frame(tokens, piece_bytes)
                    continue
                if message.get('error'):
                    from .model import is_context_error, extract_error_message, ContextLengthExceededError
                    if is_context_error(message['error']):
                        raise ContextLengthExceededError(extract_error_message(message['error']), message['error'])
                    raise RuntimeError('native control: ' + extract_error_message(message['error']))
                if 'result' not in message:
                    raise RuntimeError('native result missing')
                result = message['result']
                if streamed and streamed != result.get('tokens'):
                    raise RuntimeError('streamed and retained native tokens disagree')
                return result
    raise RuntimeError('native operation ended without a receipt')


def owner(config, ident):
    return config['namespace'] + ':' + ident


def verify(tokens):
    if not isinstance(tokens, list) or any(type(t) is not int or not 0 <= t <= 0xffffffff for t in tokens):
        raise RuntimeError('native state has invalid token identities')
    return tokens


def _rebind(config, ident, lane, expected):
    """Reassert this execution's owner after a foreign client rebinds the engine.

    The native engine binds one owner at a time, and its per-call admission lock
    cannot cover the scheduler's separate select and prefill/think calls. A direct
    ``/v1`` chat request or another control client can therefore stash this
    execution's image between those calls. The failed operation commits nothing,
    so selecting the same owner again and retrying is lossless when the exact
    retained tokens are still present.
    """
    from .native_http import CacheLost
    retained = verify(call(config, 'select', lane=lane, owner=owner(config, ident))['tokens'])
    if retained != expected:
        raise CacheLost(
            f'native control: reselect retained {len(retained)} of {len(expected)} expected tokens'
        )
    return retained


def _call_bound(config, ident, binding_lane, expected, op, *, on_frame=None, **body):
    """Run one owner-bound native operation, retrying once after a foreign rebind."""
    try:
        return call(config, op, on_frame=on_frame, **body)
    except RuntimeError as error:
        if 'requires the bound owner' not in str(error):
            raise
        _rebind(config, ident, binding_lane, expected)
        return call(config, op, on_frame=on_frame, **body)


def _prefill_chunk(config, state):
    read = config.get('read_chunk_tokens', 1024)
    if state and state.get('generated'):
        return read
    # Initial prefill ingests the prompt in large batches; the bounded lottery
    # share keeps decoders running while it does.
    return config.get('initial_prefill_chunk_tokens', max(read * 4, 4096))


def manifest(config):
    path = Path(config['cache_directory'])
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def checkpoint(config, lane, tokens, kind, native_owner=None):
    directory = manifest(config)
    key = store.digest([config.get('cache_identity', config.get('identity')), tokens,
                        *([native_owner] if kind == 'idle' else [])])
    name = 'ar_' + store.digest(config['namespace'])[:16] + '_' + key
    result = call(config, 'save', lane=lane, name=name, **({'checkout':kind} if config.get('snapshot_checkouts') else {}))
    store.atomic_json(directory / (key + '.json'), {'tokens': tokens, 'name': name, 'owner': native_owner,
        'identity': config.get('cache_identity', config.get('identity')), 'kind': kind, 'receipt': result})
    if config.get('snapshot_checkouts') and native_owner is not None:
        for old_path in directory.glob('*.json'):
            if old_path.name == key + '.json':
                continue
            try:
                old = json.loads(old_path.read_text())
                if old.get('owner') == native_owner and old.get('kind') == kind:
                    old_path.unlink()
            except (OSError, ValueError):
                continue
    return {'owner': native_owner, 'name': name, 'tokens': len(tokens), 'bytes': result.get('bytes')}


def capture_residents(config, ident, kind='idle'):
    """Capture accepted native state without releasing or changing user holds."""
    info = call(config, 'info')
    config = {**config, 'cache_identity': info['identity'], 'snapshot_checkouts': info.get('snapshot_checkouts', False)}
    native_owner = owner(config, ident)
    residents = info['owners'] if 'owners' in info else call(config, 'residents').get('owners', [])
    captures = []
    for selected in residents:
        if selected != native_owner and not selected.startswith(native_owner + ':client:'):
            continue
        tokens = verify(call(config, 'select', lane=config.get('lane', 0), owner=selected)['tokens'])
        if tokens:
            captures.append(checkpoint(config, config.get('lane', 0), tokens, kind, selected))
    return captures


def reclaim_inactive(config, protected):
    """Reclaim nonexecuting native state, preferring owners with snapshots."""
    info = call(config, 'residents')
    candidates = {item for item in info.get('owners', [])
                  if item.startswith(config['namespace'] + ':') and item not in protected}
    backed = {}
    for path in manifest(config).glob('*.json'):
        try:
            entry = json.loads(path.read_text())
            selected = entry.get('owner')
            if selected in candidates and entry.get('identity') == info.get('identity'):
                backed[selected] = max(backed.get(selected, 0), len(verify(entry['tokens'])))
        except (OSError, ValueError, KeyError, RuntimeError):
            continue
    if not candidates:
        return None
    selected = max(candidates, key=lambda item: backed.get(item, 0))
    call(config, 'release_residents', owners=[selected])
    return {'owner': selected, 'snapshot_backed': selected in backed}


def restore_prefix(config, lane, desired, native_owner, held=0, info=None):
    choices = []
    reset = False
    for path in manifest(config).glob('*.json'):
        try:
            entry = json.loads(path.read_text())
            tokens = verify(entry['tokens'])
        except (OSError, ValueError, KeyError, RuntimeError):
            continue
        if entry.get('identity') != config.get('cache_identity', config.get('identity')):
            continue
        common = 0
        for left, right in zip(tokens, desired):
            if left != right:
                break
            common += 1
        usable = len(tokens) if common == len(tokens) else 0
        if config.get('prefix_selection') and (info or {}).get('snapshot_restore_owner'):
            # Only engine-reported saved checkpoints permit divergent-tail reuse.
            # A matching attention prefix alone says nothing about recurrent state.
            receipt = entry.get('receipt')
            prefixes = receipt.get('rewind_prefixes', []) if isinstance(receipt, dict) else []
            if isinstance(prefixes, list):
                usable = max([usable, *(value for value in prefixes if type(value) is int and 0 < value <= common)])
        if held < usable:
            choices.append((usable, entry))
    for usable, entry in sorted(choices, key=lambda item: item[0], reverse=True):
        try:
            if config.get('snapshot_directory') and config.get('spill_directory'):
                memory, disk = snapshot_paths(config, entry['name'])
                if not memory.exists() and disk.exists():
                    unspill(config, entry['name'])
            result = call(config, 'restore', lane=lane, name=entry['name'],
                          **({'owner':native_owner} if (info or {}).get('snapshot_restore_owner') else {}))
            if result.get('restored') is False:
                continue
            # Native selection is the final authority, not a manifest claiming restoration.
        except (OSError, ValueError, RuntimeError):
            call(config, 'release_residents', owners=[native_owner])
            call(config, 'select', lane=lane, owner=native_owner)
            reset = True
            continue
        # A backend snapshot is opaque complete inference state. Re-select the
        # exact token prefix so recurrent and KV engines share one validation.
        actual = verify(call(config, 'select', lane=lane, owner=native_owner,
                             **({'tokens':desired} if config.get('prefix_selection') else {}))['tokens'])
        if len(actual) < usable or actual != desired[:len(actual)] or actual != entry['tokens'][:len(actual)]:
            raise RuntimeError('restored cache disagrees with its token identity')
        return {**entry, 'tokens': actual}
    return {'tokens': []} if reset else None


def _repetition_loop_detected(tokens, text=''):
    """Detect degenerate consecutive token or line repetition loops in generated output."""
    n = len(tokens)
    if n >= 96:
        for period in range(4, 65):
            need = max(64, period * 8)
            if n < need:
                continue
            tail = tokens[-need:]
            unit = tail[-period:]
            if all(tail[i] == unit[i % period] for i in range(len(tail))):
                return True
    if text and len(text) >= 240:
        lines = [line.strip() for line in text.splitlines() if len(line.strip()) >= 12]
        if len(lines) >= 12:
            tail_lines = lines[-12:]
            if len(set(tail_lines)) <= 2:
                return True
    return False


import math
import sys

OPTIONAL_SAMPLING_KEYS = (
    'temperature', 'top_p', 'top_k', 'min_p', 'seed',
    'presence_penalty', 'frequency_penalty', 'repeat_penalty',
)
OPTIONAL_SAMPLING_FALLBACKS = {
    'presence_penalty': 0.0,
    'frequency_penalty': 0.0,
    'repeat_penalty': 1.0,
    'min_p': None,
    'top_k': None,
    'seed': None,
    'top_p': None,
}
_UNSUPPORTED_SAMPLING: dict[str, dict[str, object]] = {}
_WEIGHTS_RESIDENT: dict[str, bool] = {}


def _is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def normalize_sampling(body: dict) -> tuple[dict, list[dict]]:
    """Defaults-first optional sampling normalizer: usable overrides apply; unusable values warn and stay default."""
    sampling = {}
    adjustments = []
    validators = {
        'temperature': lambda v: _is_finite_number(v) and v >= 0.0,
        'top_p': lambda v: _is_finite_number(v) and 0.0 < v <= 1.0,
        'min_p': lambda v: _is_finite_number(v) and 0.0 <= v <= 1.0,
        'top_k': lambda v: type(v) is int and v >= 0,
        'seed': lambda v: type(v) is int,
        'presence_penalty': lambda v: _is_finite_number(v),
        'frequency_penalty': lambda v: _is_finite_number(v),
        'repeat_penalty': lambda v: _is_finite_number(v) and v > 0.0,
    }
    for key in OPTIONAL_SAMPLING_KEYS:
        if key not in body or body[key] is None:
            continue
        raw = body[key]
        if validators[key](raw):
            sampling[key] = raw
        else:
            fallback = OPTIONAL_SAMPLING_FALLBACKS.get(key)
            if fallback is not None:
                sampling[key] = fallback
            adj = {
                'setting': key,
                'requested': repr(raw),
                'applied': fallback,
                'reason': f'unusable optional sampling value for {key}; retained default',
            }
            adjustments.append(adj)
            print(f"cointos_scheduler.control_socket: ignoring unusable optional setting {key}={raw!r}; "
                  f"retaining default {fallback!r}", file=sys.stderr)
    return sampling, adjustments


def _resolve_output_limit(body: dict, config: dict) -> tuple[int, list[dict]]:
    default_limit = config.get('output', 32768)
    if type(default_limit) is not int or default_limit <= 0:
        default_limit = 32768
    for key in ('max_completion_tokens', 'max_tokens'):
        if key in body and body[key] is not None:
            val = body[key]
            if type(val) is int and val > 0:
                return val, []
            adj = {
                'setting': key,
                'requested': repr(val),
                'applied': default_limit,
                'reason': f'unusable optional {key}; retained default {default_limit}',
            }
            print(f"cointos_scheduler.control_socket: ignoring unusable optional {key}={val!r}; "
                  f"retaining default {default_limit}", file=sys.stderr)
            return default_limit, [adj]
    return default_limit, []


def _rejected_optional_settings(error_message: str, sampling: dict) -> list[str]:
    low = str(error_message).lower()
    matched = []
    for key, fallback in OPTIONAL_SAMPLING_FALLBACKS.items():
        if key not in sampling:
            continue
        if fallback is not None and sampling[key] == fallback:
            continue
        if key in low:
            matched.append(key)
    return matched


def _apply_sampling_fallback(sampling: dict, key: str, fallback: object) -> None:
    if fallback is None:
        sampling.pop(key, None)
    else:
        sampling[key] = fallback


def _close_early_thought(config, state, text, limit):
    """Replace premature EOS with a verified close, leaving room for an answer."""
    generated = state['generated']
    has_end = text.endswith(chat.END_OF_TURN)
    if len(generated) - int(has_end) + 1 >= limit:
        return False
    marker = state['reader'].get('think_close_marker', '</think>')
    close = verify(call(config, 'tokenize', text=marker, allow_special=True)['tokens'])
    if len(close) != 1 or call(config, 'text', tokens=close)['content'] != marker:
        raise RuntimeError('cannot verify closing token for unfinished native reasoning')
    if has_end:
        if call(config, 'text', tokens=generated[-1:])['content'] not in chat.END_OF_TURN:
            raise RuntimeError('cannot isolate end token after unfinished native reasoning')
        generated.pop()
    # The next step verifies the new prefix and prefills the closing token.
    generated.extend(close)
    state.pop('decoded_text', None)
    state['recovered_thought'] = True
    return True


def step(config, ident, body, state, *, on_chunk=None):
    lane = config.get('lane', 0)
    info = call(config, 'info')
    if info.get('resident_switch') is not True:
        raise RuntimeError('native adapter needs resident context selection')
    if config.get('identity') and not info.get('identity', '').startswith(config['identity']):
        raise RuntimeError('native engine identity changed')
    if not info.get('identity'):
        raise RuntimeError('native engine did not advertise its identity')
    config = {**config, 'cache_identity': info['identity'], 'snapshot_checkouts': info.get('snapshot_checkouts', False)}
    if config.get('model') and info.get('weights_resident') is True:
        _WEIGHTS_RESIDENT[config['model']] = True
    if state is not None and state.get('engine_identity') != info['identity']:
        raise RuntimeError('native engine changed during a retained request')
    # This Qwen4 bridge keeps rewind checkpoints in the resident. 'save'
    # serializes the entire hybrid state to disk, even at adjacent boundaries.
    # Leave durable capture to idle, interruption, eviction and retirement.
    resident_guard = (config.get('resident_guards')
                      and config.get('prefix_selection') and info.get('prompt_guard')
                      and info.get('resident_history') and info.get('snapshot_checkouts'))
    eager = config.get('snapshots') and not resident_guard
    need = info.get('resident_state_bytes')
    existing = info.get('owners') if isinstance(info.get('owners'), list) else None
    if type(need) is int and need > 0:
        if existing is None:
            existing = call(config, 'residents').get('owners', [])
        reserved_weights=reserved_weight_bytes(config,info)
        room=available_bytes()-reserved_weights-config.get('reserve_bytes',0)
        if owner(config, ident) not in existing and room < need:
            return {'state': state, 'done': False, 'chunks': [], 'blocked': 'waiting for physical resident memory'}
    if state is None:
        conversation = {key: body[key] for key in ('messages', 'tools') if key in body}
        template={**config.get('template',{}),**body.get('chat_template_kwargs',{})}
        if body.get('reasoning_effort') is not None:template['reasoning_effort']=body['reasoning_effort']
        defaults = {}
        if config.get('model', '').lower().split('/')[-1].startswith('qwen4-35b-a3b'):
            template, cap, defaults = reasoning.qwen4_options(body, template)
            if cap is not None:
                conversation['reasoning_budget'] = cap
        if template:conversation['template']=template
        prepared = chat.prepare(conversation)
        rendered = call(config, 'render', **prepared)
        capacities = [value for value in (config.get('context'), info.get('context')) if type(value) is int and value > 0]
        capacity = min(capacities) if capacities else None
        if capacity is not None and len(rendered['tokens']) > capacity:
            from .model import ContextLengthExceededError
            raise ContextLengthExceededError(f'rendered prompt has {len(rendered["tokens"])} tokens; context limit is {capacity}')
        def tokenize(text, *, allow_special=False):
            return call(config, 'tokenize', text=text, **({'allow_special': True} if allow_special else {}))['tokens']
        shared = 0
        system = []
        for message in conversation['messages']:
            if message['role'] not in ('system', 'developer'):
                break
            system.append(message)
        initial = []
        if system and eager:
            for count in range(1, len(system) + 1):
                prefix = call(config, 'render', **chat.prepare({**conversation, 'messages': system[:count] + [{'role': 'user', 'content': ''}]}))['tokens']
                alternate = call(config, 'render', **chat.prepare({**conversation, 'messages': system[:count] +
                    [{'role': 'assistant', 'content': ''}, {'role': 'user', 'content': ''}]}))['tokens']
                common = 0
                for left, right, other in zip(prefix, rendered['tokens'], alternate):
                    if left != right or left != other:
                        break
                    common += 1
                if 0 < common < len(rendered['tokens']):
                    initial.append(common)
            initial = sorted(set(initial))
            shared = max(initial, default=0)
        retained = 0
        count = body.get('runtime_prefix_messages')
        if count is not None:
            if type(count) is not int or not 1 <= count < len(conversation['messages']):
                raise ValueError('invalid retained message prefix boundary')
        if count is not None and not resident_guard:
            rendered_prefix = call(config, 'render', **chat.prepare({**conversation, 'messages':
                conversation['messages'][:count] + [{'role': 'user', 'content': ''}]}))['tokens']
            for left, right in zip(rendered_prefix, rendered['tokens']):
                if left != right:
                    break
                retained += 1
            if not shared < retained < len(rendered['tokens']):
                retained = 0
        state = {'engine_identity': info['identity'], 'shared': shared, 'initial': initial, 'retained': retained, 'prompt': verify(rendered['tokens']), 'generated': [], 'text': '', 'reasoning': '',
                 'reader': chat.reader(conversation, rendered['prompt'], tokenize), 'started': int(time.time()),
                 'prompt_guard':max(0,len(rendered['tokens'])-32) if info.get('prompt_guard') else 0,
                 'decode_seconds':0,'prefill_seconds':0,'prefill_tokens':0}
        if defaults:
            state['sampling_defaults'] = defaults
    # The closing token must enter native KV through ordinary verified prefill.
    # Limit each decode call so no MTP batch can cross the reasoning boundary.
    reader = state['reader']
    budget = reader.get('reasoning_budget')
    decode_limit = config.get('chunk_tokens', 32)
    if budget is not None and reader['think_end'] not in state['generated']:
        output, _ = _resolve_output_limit(body, config)
        available = min(budget - reader.get('reasoning_used', 0), output * 3 // 4)
        left = available - len(state['generated'])
        if left <= 0:
            state['generated'].append(reader['think_end'])
            state.pop('decoded_text', None)  # Re-decode the forced boundary before live deltas.
        else:
            decode_limit = min(decode_limit, left)
    tokens = state['prompt'] + state['generated']
    native_owner = owner(config, ident)
    selected = {'tokens':tokens} if config.get('prefix_selection') else {}
    held = verify(call(config, 'select', lane=lane, owner=native_owner, **selected)['tokens'])
    resident_owners = existing if existing is not None else info.get('owners')
    stale_resident = (
        not held
        and bool(config.get('prefix_selection'))
        and isinstance(resident_owners, list)
        and native_owner in resident_owners
    )
    if stale_resident or not (len(held) <= len(tokens) and tokens[:len(held)] == held):
        # A changed prompt selects a fresh owner state; no token-count-only continuation.
        call(config, 'release_residents', owners=[native_owner])
        held = verify(call(config, 'select', lane=lane, owner=native_owner)['tokens'])
    # A successful selection of this same request's last committed prefix
    # needs no second search of the on-disk manifest.
    continuing = resident_guard and held and len(held) == state.get('prefill_position')
    if not continuing and config.get('snapshots', False) and len(held) < len(tokens) and (not held or info.get('snapshot_restore_owner')):
        restored = restore_prefix(config, lane, tokens, native_owner, len(held), info)
        if restored:
            held = restored['tokens']
    reading = len(held) < len(tokens)
    if reading:
        chunk = _prefill_chunk(config, state)
        end = min(len(tokens), len(held) + chunk)
        boundaries = [value for value in (*state.get('initial', []), state.get('shared', 0), state.get('retained', 0), state.get('prompt_guard',0))
            if len(held) < value < end]
        if boundaries:
            end = min(boundaries)
        prefill_ok = False
        try:
            throughput.phase('prefill')
            # Sample inside the scheduling quantum. Keep the full token
            # identity check at its end, before committing scheduler state.
            pos = len(held)
            elapsed = 0
            processed = 0
            while pos < end:
                stop = min(pos + config.get('prefill_progress_tokens', chunk), end) if resident_guard else end
                progress = _call_bound(config, ident, lane, tokens[:pos], 'prefill',
                                lane=lane, tokens=tokens[:stop], held=pos,
                                max_input_tokens=chunk,
                                **({'stream': True} if config.get('url') and info.get('prefill_stream') else {}),
                                **({'keep_prefix':stop==state.get('prompt_guard')} if info.get('prompt_guard') else {}))
                count = progress.get('prefill_tokens', 0)
                seconds = progress.get('prefill_seconds', 0)
                if resident_guard and (progress.get('position') != stop or count != stop - pos):
                    raise RuntimeError('native prefill progress disagrees with requested suffix')
                if type(count) is int and count > 0:
                    streamed_pf = int(progress.get('_streamed_prefill_tokens') or 0)
                    rem = count - streamed_pf
                    if rem > 0:
                        throughput.observe_prefill(
                            rem,
                            seconds=seconds if streamed_pf == 0 else None,
                            position=stop,
                            total=len(tokens),
                        )
                processed += count
                elapsed += seconds
                pos = stop
            if resident_guard:
                progress = {**progress, 'cache_tokens':len(held), 'prefill_tokens':processed,
                            'prefill_seconds':elapsed}
            prefill_ok = True
        except RuntimeError as error:
            from .native_http import CacheLost
            if not isinstance(error,CacheLost):raise
            release(config,ident)
            return {'state':state,'done':False,'chunks':[],'cache_reset':True}
        finally:
            if not prefill_ok or end >= len(tokens):
                throughput.phase(None)
        actual = verify(call(config, 'select', lane=lane, owner=owner(config, ident))['tokens'])
        if actual != tokens[:end]:
            raise RuntimeError('native prefill retained an unexpected context')
        for key in ('prefill_seconds','prefill_tokens'):
            state[key]=state.get(key,0)+progress.get(key,0)
        state['prefill_position'] = end
        snapshot_end = state.get('prompt_guard') or len(tokens)
        if eager and end in (*state.get('initial', []), state.get('shared'), state.get('retained'), snapshot_end):
            try:
                checkout = 'shared' if end == state.get('shared') else 'history' if end == state.get('retained') else 'initial:' + str(state['initial'].index(end)) if end in state.get('initial', []) else 'guard' if end == state.get('prompt_guard') else 'prefix'
                checkpoint(config, lane, actual, checkout, native_owner)
            except (OSError, ValueError, RuntimeError) as error:
                state['cache_error'] = str(error)
        return {'state': state, 'done': False, 'chunks': [],'native_metrics':progress}
    limit, limit_adjustments = _resolve_output_limit(body, config)
    remaining = limit - len(state['generated'])
    reported = set(state.get('adjustments_reported') or ())
    adjustments = []
    for adj in limit_adjustments:
        if adj['setting'] not in reported:
            reported.add(adj['setting'])
            adjustments.append(adj)
    emitted_live = [False]
    chunk_id = 'chatcmpl-' + store.digest([ident, state['started']])[:24]
    if remaining <= 0:
        result = {'tokens': [], 'done': True}
    else:
        sampling, norm_adjustments = normalize_sampling(body)
        sampling = {**state.get('sampling_defaults', {}), **sampling}
        for adj in norm_adjustments:
            if adj['setting'] not in reported:
                reported.add(adj['setting'])
                adjustments.append(adj)
        engine_id = state.get('engine_identity') or info.get('identity') or ''
        known_unsupported = _UNSUPPORTED_SAMPLING.get(engine_id) or {}
        for key, fallback in known_unsupported.items():
            if key in sampling and (fallback is None or sampling[key] != fallback):
                requested = sampling[key]
                _apply_sampling_fallback(sampling, key, fallback)
                if key not in reported:
                    reported.add(key)
                    adjustments.append({
                        'setting': key, 'requested': requested, 'applied': fallback,
                        'reason': 'cached unsupported optional setting on engine ' + engine_id,
                    })
        stream_live = on_chunk is not None and bool(body.get('stream'))
        base_text = ''
        if stream_live:
            if 'decoded_text' in state:
                base_text = state['decoded_text']
            elif state['generated']:
                base_text = call(config, 'text', tokens=state['generated'])['content']
        for _ in range(len(OPTIONAL_SAMPLING_FALLBACKS) + 1):
            live_on_frame = None
            # A step boundary can split a multi-byte token sequence. The intermediate
            # detokenization then ends in U+FFFD, which the next step's full
            # detokenization may replace with the completed character. Never seed a
            # live parse with that pending replacement; emit the exact final delta.
            if stream_live and not base_text.endswith('\ufffd'):
                inc_decoder = codecs.getincrementaldecoder('utf-8')('strict')
                live_buf = [base_text]
                allow_tools = bool(state['reader'].get('allow_tools', True))
                live_suspended = [False]

                def live_on_frame(_frame_tokens, piece_bytes):
                    if live_suspended[0]:
                        return
                    try:
                        piece_text = inc_decoder.decode(piece_bytes, final=False)
                    except UnicodeDecodeError:
                        live_suspended[0] = True
                        return
                    if not piece_text:
                        return
                    if '\ufffd' in piece_text:
                        live_suspended[0] = True
                        return
                    candidate = live_buf[0] + piece_text
                    parsed_live = chat.read(state['reader'], candidate, False)
                    live_delta = {}
                    pending = {}
                    for source, target in [('content', 'content'), ('reasoning', 'reasoning_content')]:
                        previous = state['text' if source == 'content' else 'reasoning']
                        current = parsed_live.get(source, '')
                        if source == 'content' and allow_tools:
                            current = current.rstrip('\n')
                        if not current.startswith(previous):
                            live_suspended[0] = True
                            return
                        if len(current) > len(previous):
                            live_delta[target] = current[len(previous):]
                            pending[source] = current
                    live_buf[0] = candidate
                    for source, current in pending.items():
                        state['text' if source == 'content' else 'reasoning'] = current
                    if live_delta:
                        emitted_live[0] = True
                        on_chunk('data: ' + json.dumps({
                            'id': chunk_id, 'object': 'chat.completion.chunk',
                            'created': state['started'], 'model': config['model'],
                            'choices': [{'index': 0, 'delta': live_delta, 'finish_reason': None}],
                        }) + '\n\n')
            try:
                throughput.phase('decode')
                result = _call_bound(config, ident, lane, tokens, 'think', on_frame=live_on_frame,
                    lane=lane, tokens=tokens, held=len(held),
                    max_new=min(decode_limit, remaining),
                    sampling=sampling,
                    max_input_tokens=config.get('read_chunk_tokens', 1024), stream=True)
                break
            except RuntimeError as error:
                from .native_http import CacheLost
                if isinstance(error, CacheLost):
                    resets = int(state.get('cache_resets') or 0) + 1
                    if resets > 2:
                        raise RuntimeError(f'native control: {error} (persisted after {resets - 1} cache resets)') from None
                    state['cache_resets'] = resets
                    release(config, ident)
                    return {'state': state, 'done': False, 'chunks': [], 'cache_reset': True}
                rejected = _rejected_optional_settings(str(error), sampling)
                if not rejected:
                    raise
                cache = _UNSUPPORTED_SAMPLING.setdefault(engine_id, {})
                for key in rejected:
                    fallback = OPTIONAL_SAMPLING_FALLBACKS[key]
                    requested = sampling[key]
                    _apply_sampling_fallback(sampling, key, fallback)
                    cache[key] = fallback
                    reported.add(key)
                    adj = {'setting': key, 'requested': requested, 'applied': fallback, 'reason': str(error)}
                    adjustments.append(adj)
                    print(f"cointos_scheduler.control_socket: optional setting {key}={requested!r} rejected by {engine_id}; "
                          f"falling back to {fallback!r} ({error})", file=sys.stderr)
            finally:
                throughput.phase(None)
        if reported:
            state['adjustments_reported'] = sorted(reported)
        new = verify(result.get('tokens'))
        if len(new) > min(decode_limit, remaining):
            raise RuntimeError('native step exceeded its requested token boundary')
        if result.get('held') != len(tokens) + len(new) or (not new and not result.get('done')):
            raise RuntimeError('native step receipt does not establish retained state')
        state['generated'].extend(new)
        state['decode_seconds']=state.get('decode_seconds',0)+result.get('generation_seconds',0)
        for key in ('prefill_seconds','prefill_tokens'):
            state[key]=state.get(key,0)+result.get(key,0)
    done = result['done'] or len(state['generated']) >= limit
    text = call(config, 'text', tokens=state['generated'])['content'] if state['generated'] else ''
    state['decoded_text'] = text
    loop_stopped = False
    if not done and _repetition_loop_detected(state['generated'], text):
        if budget is not None and reader['think_end'] not in state['generated']:
            # Spend the remaining output allowance on a response, even if the
            # reasoning loop starts before its nominal budget runs out.
            reader['reasoning_budget'] = 0
        else:
            done = True
            loop_stopped = True
    parsed = chat.read(state['reader'], text, done)
    if (done and result['done'] and not loop_stopped and reader.get('thinking')
            and parsed['reasoning'] and not parsed['content'].strip() and not parsed['tool_calls']
            and len(state['generated']) < limit):
        if state.get('recovered_thought'):
            raise RuntimeError('native generation ended without an answer after closing reasoning')
        if parsed['phase'] == 'reasoning' and _close_early_thought(config, state, text, limit):
            done = False
            adjustments.append({'setting': 'reasoning', 'requested': 'auto', 'applied': 'close',
                                'reason': 'native generation stopped inside reasoning before an answer'})
    allow_tools = bool(state['reader'].get('allow_tools', True))
    delta = {}
    for source, target in [('content', 'content'), ('reasoning', 'reasoning_content')]:
        previous = state['text' if source == 'content' else 'reasoning']
        current = parsed.get(source, '')
        # Live streaming withholds trailing newlines in content; keep the
        # checkpointed text in the same form until the final frame so a
        # following tool call (which also trims them) cannot shrink output.
        if source == 'content' and allow_tools and not done:
            current = current.rstrip('\n')
        if not current.startswith(previous):
            if source == 'content' and allow_tools and previous.rstrip('\n') == current:
                current = previous
            else:
                raise RuntimeError('native decoding rewrote previously emitted output')
        if current[len(previous):]:
            delta[target] = current[len(previous):]
        state['text' if source == 'content' else 'reasoning'] = current
    calls = parsed.get('tool_calls', [])
    if done and calls:
        delta['tool_calls'] = [{**item, 'index': index} for index, item in enumerate(calls)]
    finish = ('tool_calls' if calls else 'length' if (len(state['generated']) >= limit or loop_stopped) else 'stop') if done else None
    response = {'id': chunk_id, 'object': 'chat.completion.chunk',
                'created': state['started'], 'model': config['model'],
                'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
    if done:
        prompt=len(state['prompt']);completion=len(state['generated'])
        response['usage']={'prompt_tokens':prompt,'completion_tokens':completion,'total_tokens':prompt+completion,
            'prompt_tokens_details':{'cached_tokens':max(0,prompt-state.get('prefill_tokens',0))}}
        response['timings']={'predicted_n':completion,'predicted_ms':state.get('decode_seconds',0)*1000,
                            'prompt_ms':state.get('prefill_seconds',0)*1000,'prompt_n':state.get('prefill_tokens',0)}
    if body.get('stream') and not done and not delta and emitted_live[0]:
        chunks = []
    else:
        chunks = ['data: ' + json.dumps(response) + '\n\n']
        if done:
            chunks.append('data: [DONE]\n\n')
    if not body.get('stream'):
        chunks = [json.dumps({**response, 'object': 'chat.completion', 'choices': [{
            'index': 0, 'message': {'role': 'assistant', 'content': parsed.get('content', ''),
                **({'reasoning_content':parsed['reasoning']} if parsed.get('reasoning') else {}),
                **({'tool_calls': calls} if calls else {})}, 'finish_reason': finish}]})] if done else []
    return {
        'state': state, 'done': done, 'chunks': chunks, 'native_metrics': result,
        **({'adjustments': adjustments} if adjustments else {}),
    }


def release(config, ident):
    call(config, 'release_residents', owners=[owner(config, ident)])


def copy_snapshot(source, target):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex)
    try:
        with source.open('rb') as incoming, temporary.open('xb') as outgoing:
            os.chmod(temporary, 0o600)
            shutil.copyfileobj(incoming, outgoing)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        with source.open('rb') as incoming, temporary.open('rb') as outgoing:
            if hashlib.file_digest(incoming, 'sha256').digest() != hashlib.file_digest(outgoing, 'sha256').digest():
                raise RuntimeError('snapshot copy checksum mismatch; original retained')
        os.replace(temporary, target)
        descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def snapshot_paths(config, name):
    prefix = 'ar_' + store.digest(config['namespace'])[:16] + '_'
    if not name.startswith(prefix) or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in name):
        raise ValueError('snapshot does not belong to this runtime namespace')
    return Path(config['snapshot_directory']) / (name + '.bin'), Path(config['spill_directory']) / (name + '.bin')


def spill(config, name):
    memory, disk = snapshot_paths(config, name)
    copy_snapshot(memory, disk)
    memory.unlink()


def unspill(config, name):
    memory, disk = snapshot_paths(config, name)
    copy_snapshot(disk, memory)
    disk.unlink()


def meminfo_bytes(field):
    prefix = field + ':'
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith(prefix):
            return int(line.split()[1]) * 1024
    return None


def available_bytes():
    value = meminfo_bytes('MemAvailable')
    if value is None:
        raise RuntimeError('physical memory availability is unknown')
    return value


def locked_bytes():
    try:
        return meminfo_bytes('Mlocked') or 0
    except (OSError, ValueError):
        return 0


def reserved_weight_bytes(config, info=None):
    """Weight bytes not already excluded from OS MemAvailable.

    MemAvailable still counts reclaimable weights, so reserve those. Once the
    host mlock pin makes them unevictable, MemAvailable already omits them and
    subtracting the configured size again would double-count locked RAM.
    """
    if (info or {}).get('weights_resident') is True:
        return 0
    weights = config.get('weights_bytes', 0) or 0
    return max(0, weights - locked_bytes())


def retire(config, ident):
    lane = config.get('lane', 0)
    native_owner = owner(config, ident)
    owners = [native_owner]
    try:
        existing = call(config, 'residents').get('owners', [])
        owners += [item for item in existing if item.startswith(native_owner+':client:')]
        if native_owner not in existing or not config.get('snapshots'):
            return
        tokens = verify(call(config, 'select', lane=lane, owner=native_owner)['tokens'])
        if tokens and config.get('snapshots'):
            info = call(config, 'info')
            checkpoint({**config, 'cache_identity': info['identity']}, lane, tokens, 'retired')
    finally:
        call(config, 'release_residents', owners=owners)
