"""Upstream OpenAI-compatible transport and optional safe-step backend plugins."""
import asyncio
import copy
import importlib
import json
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
from urllib.parse import urlparse

from aiohttp import ClientSession, ClientTimeout


class ContextLengthExceededError(RuntimeError):
    def __init__(self, message, payload=None):
        super().__init__(message)
        self.payload = payload


def is_context_error(data, status=None, _depth=0):
    if not data or _depth > 4:
        return False
    if isinstance(data, dict):
        if str(data.get('name','')).lower() in ('contextoverflowerror','contextlengthexceedederror'):
            return True
        if any(is_context_error(data.get(key), status, _depth+1) for key in ('data','error','cause','response','body') if isinstance(data.get(key),(dict,str))):
            return True
        err = data.get('error')
        if isinstance(err, dict):
            code = str(err.get('code', '')).lower()
            msg = str(err.get('message', '')).lower()
        elif isinstance(err, str):
            code = ''
            msg = err.lower()
        else:
            code = str(data.get('code', '')).lower()
            msg = str(data.get('message', '')).lower()
    elif isinstance(data, str):
        code = ''
        msg = data.lower()
    else:
        return False
    if 'context_length_exceeded' in code or 'context_length_exceeded' in msg:
        return True
    markers = ('context_length_exceeded','context exhausted','prompt is too long','prompt too long',
               'prompt longer than the context','longer than the context',
               'maximum context length','too many tokens','exceeds the available context size',
               # qwen4serve's native validate_batch refuses an append that overruns the
               # remaining context with this exact wording. Unmatched, the refusal is
               # retryable and the turn replays an impossible prompt forever instead of
               # exhausting the execution so context control can bind a successor.
               'native batch tokens or context',
               # A hosted gateway answers HTTP 413 when the serialized request body is
               # over its size cap, which a long native history reaches before any
               # token-based compaction threshold. It surfaces as
               # provider.invalid-request, but replaying the identical retained history
               # can never succeed: it is a size rejection, not a schema rejection.
               # Unmatched, the execution stays inference_blocked with no exhaustion
               # event, so no successor can bind.
               'request entity too large','entity too large','payload too large',
               'request body too large','body too large','content too large')
    if any(marker in msg for marker in markers):return True
    return any(noun in msg for noun in ('context length','context window','context limit','context size')) and any(
        qualifier in msg for qualifier in ('exceed','exhaust','too large','too long','overflow'))



def extract_error_message(data):
    if isinstance(data, dict):
        err = data.get('error')
        if isinstance(err, dict) and err.get('message'):
            return str(err['message'])
        if isinstance(err, str):
            return err
        if data.get('message'):
            return str(data['message'])
    elif isinstance(data, str):
        return data
    return 'Context length exceeded'


MODE_ALIASES = {
    'whole-turn': 'request',
    'whole_turn': 'request',
    'whole turn': 'request',
    'chunked': 'step',
}
MODE_LABELS = {
    'request': 'whole-turn',
    'step': 'chunked',
    'opencode': 'opencode',
}


def mode_label(mode):
    if isinstance(mode, str):
        low = mode.strip().lower()
        canonical = MODE_ALIASES.get(low, low)
        return MODE_LABELS.get(canonical, mode)
    return str(mode) if mode is not None else 'unknown'


def validate(backend):
    if isinstance(backend.get('mode'), str):
        normalized_mode = backend['mode'].strip().lower()
        normalized_mode = MODE_ALIASES.get(normalized_mode, normalized_mode)
        if normalized_mode in ('request', 'step', 'opencode'):
            backend['mode'] = normalized_mode
    if backend.get('mode') not in ('request', 'step', 'opencode'):
        raise ValueError('backend mode must be whole-turn (request), chunked (step), or opencode')
    if isinstance(backend.get('location'), str):
        normalized_loc = backend['location'].strip().lower()
        if normalized_loc in ('local', 'hosted'):
            backend['location'] = normalized_loc
    if backend.get('location') not in ('local', 'hosted'):
        raise ValueError('backend location must be explicit: local or hosted')
    if type(backend.get('upstream_scheduler',False)) is not bool:raise ValueError('upstream_scheduler must be boolean')
    if backend.get('upstream_scheduler') and backend['mode']!='request':raise ValueError('upstream_scheduler requires whole-turn (request) mode')
    if backend['mode'] == 'request':
        parsed = urlparse(backend.get('url', ''))
        if parsed.scheme not in ('http', 'https') or parsed.username or parsed.password:
            raise ValueError('backend URL must be HTTP(S)')
    elif backend['mode'] == 'step' and not backend.get('adapter'):
        raise ValueError('chunked (step) mode requires a native adapter module')
    elif backend['mode'] == 'opencode' and not backend.get('provider'):
        raise ValueError('opencode mode requires a provider')
    if not isinstance(backend.get('body_defaults', {}), dict) or {'messages','tools','model','stream'} & backend.get('body_defaults', {}).keys():
        raise ValueError('body_defaults may add provider metadata, not replace execution payloads')
    if backend.get('message_prefix_field') in ('messages','tools','model','stream'):
        raise ValueError('message prefix metadata cannot replace execution fields')
    if not backend.get('model'):
        raise ValueError('backend model is required')


def _retry_after(header):
    if not header:
        return None
    text = str(header).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return seconds
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        seconds = (dt - datetime.now(timezone.utc)).total_seconds()
        if not math.isfinite(seconds):
            return None
        return max(0.0, seconds)
    except Exception:
        return None


def headers(backend):
    value = {'Content-Type': 'application/json', **backend.get('headers', {})}
    if backend.get('api_key_env'):
        key = os.environ.get(backend['api_key_env'])
        if not key:
            raise ValueError('backend credential environment variable is unavailable')
        value['Authorization'] = 'Bearer ' + key
    return value


def without_images(body):
    """Replace rejected image parts with visible errors, preserving tool pairing."""
    result = copy.deepcopy(body)
    removed = 0
    for message in result.get('messages', []):
        content = message.get('content')
        if not isinstance(content, list):
            continue
        for index, part in enumerate(content):
            if isinstance(part, dict) and part.get('type') in ('image_url', 'input_image'):
                content[index] = {'type': 'text', 'text':
                    '[Image input error: the inference backend rejected this image because '
                    'image input is unavailable. The image was omitted so you can continue. '
                    'Do not claim to have inspected it.]'}
                removed += 1
    return result if removed else None


import sys

_NO_STREAM_TOOL_LOGPROBS: set[tuple[str, str]] = set()
_OPTIONAL_SETTING_FALLBACKS = {
    'presence_penalty': 0.0,
    'frequency_penalty': 0.0,
    'repeat_penalty': 1.0,
    'min_p': None,
    'top_k': None,
    'seed': None,
}
_UNSUPPORTED_FORWARD_SETTINGS: dict[tuple[str, str], dict[str, object]] = {}


async def forward(backend, body, emit, *, image_fallback=True, logprobs_fallback=True, adjusted_settings=None):
    """Preserve framing; recover explicit unsupported-image or optional-setting rejections once per setting."""
    target = backend['url'].rstrip('/') + '/chat/completions'
    endpoint_key = (target, backend['model'])
    payload = {key: value for key, value in body.items() if not key.startswith('runtime_')}
    defaults = dict(backend.get('body_defaults', {}))
    streaming_tools = bool(payload.get('stream')) and bool(payload.get('tools'))
    if not logprobs_fallback or (
        streaming_tools
        and endpoint_key in _NO_STREAM_TOOL_LOGPROBS
        and 'logprobs' not in body
        and 'top_logprobs' not in body
    ):
        defaults.pop('logprobs', None)
        defaults.pop('top_logprobs', None)
    payload.update(defaults)
    payload['model'] = backend['model']
    for key, fallback in (_UNSUPPORTED_FORWARD_SETTINGS.get(endpoint_key) or {}).items():
        if key in payload and (fallback is None or payload[key] != fallback):
            if fallback is None:
                payload.pop(key, None)
            else:
                payload[key] = fallback
    prefix = body.get('runtime_prefix_messages')
    if backend.get('message_prefix_field') and type(prefix) is int and 0 < prefix < len(payload['messages']):
        payload[backend['message_prefix_field']] = prefix
    outgoing_headers = headers(backend)
    if backend.get('session_header'):
        outgoing_headers[backend['session_header']] = body['runtime_instance']
    async with ClientSession(timeout=ClientTimeout(total=backend.get('timeout'),
            sock_connect=backend.get('connect_timeout') or 10,
            sock_read=backend.get('read_timeout') or 300)) as client:
        async with client.post(target, json=payload, headers=outgoing_headers) as response:
            if response.status != 200:
                raw = await response.read()
                try:
                    err_json = json.loads(raw)
                except Exception:
                    err_json = raw.decode(errors='replace')
                reason = extract_error_message(err_json).lower()
                if (
                    logprobs_fallback
                    and response.status == 400
                    and 'logprobs' in reason
                    and 'logprobs' not in body
                    and 'top_logprobs' not in body
                    and ('logprobs' in payload or 'top_logprobs' in payload)
                ):
                    if streaming_tools:
                        _NO_STREAM_TOOL_LOGPROBS.add(endpoint_key)
                    return await forward(backend, body, emit, image_fallback=image_fallback, logprobs_fallback=False, adjusted_settings=adjusted_settings)
                if response.status == 400:
                    already = set(adjusted_settings or ())
                    rejected = [
                        key for key, fallback in _OPTIONAL_SETTING_FALLBACKS.items()
                        if key not in already and key in payload
                        and (fallback is None or payload[key] != fallback)
                        and key in reason
                    ]
                    if rejected:
                        cache = _UNSUPPORTED_FORWARD_SETTINGS.setdefault(endpoint_key, {})
                        for key in rejected:
                            fallback = _OPTIONAL_SETTING_FALLBACKS[key]
                            cache[key] = fallback
                            print(f"cointos_scheduler.model: optional setting {key}={payload[key]!r} rejected by {backend['model']}; "
                                  f"falling back to {fallback!r} ({extract_error_message(err_json)})", file=sys.stderr)
                        return await forward(
                            backend, body, emit,
                            image_fallback=image_fallback,
                            logprobs_fallback=logprobs_fallback,
                            adjusted_settings=already | set(rejected),
                        )
                if image_fallback and response.status == 400 and any(term in reason for term in (
                        'model does not support image input',
                        'image input requires a matching --mmproj')):
                    sanitized = without_images(body)
                    if sanitized is not None:
                        return await forward(backend, sanitized, emit, image_fallback=False, logprobs_fallback=logprobs_fallback, adjusted_settings=adjusted_settings)
                if is_context_error(err_json, response.status):
                    msg = extract_error_message(err_json)
                    raise ContextLengthExceededError(msg, err_json)
                err = RuntimeError(f'upstream refused request (HTTP {response.status}): {extract_error_message(err_json)}')
                retry_after = _retry_after(response.headers.get('Retry-After'))
                if retry_after is not None:
                    err.retry_after = retry_after
                raise err
            if not payload.get('stream'):
                result = await response.json()
                if not result.get('choices'):
                    raise RuntimeError('upstream response has no choices')
                await emit(json.dumps(result).encode())
                return
            done = False
            async for line in response.content:
                if line.startswith(b'data:'):
                    data = line[5:].strip()
                    if data == b'[DONE]':
                        done = True
                    elif data:
                        value = json.loads(data)
                        if value.get('error'):
                            if is_context_error(value.get('error')):
                                msg = extract_error_message(value.get('error'))
                                raise ContextLengthExceededError(msg, value)
                            raise RuntimeError(f'upstream reported a streaming error: {extract_error_message(value.get("error"))}')
                await emit(line)
            if not done:
                raise RuntimeError('upstream stream ended before [DONE]; acceptance is uncertain')


def adapter(backend):
    return importlib.import_module(backend['adapter'])


async def step(backend, owner, body, state, emit):
    """Adapter.step returns state/done at a backend-confirmed preemption boundary."""
    import inspect
    step_fn = adapter(backend).step
    merged_body = {**body, **backend.get('body_defaults', {})}
    stream_futures = []
    kwargs = {}
    if merged_body.get('stream') and 'on_chunk' in inspect.signature(step_fn).parameters:
        loop = asyncio.get_running_loop()
        emit_lock = asyncio.Lock()

        async def _emit_ordered(raw):
            async with emit_lock:
                await emit(raw)

        def _on_chunk(data):
            raw = data.encode() if isinstance(data, str) else data
            stream_futures.append(asyncio.run_coroutine_threadsafe(_emit_ordered(raw), loop))

        kwargs['on_chunk'] = _on_chunk

    try:
        native = asyncio.create_task(asyncio.to_thread(step_fn, backend, owner, merged_body, state, **kwargs))
        try:
            result = await asyncio.shield(native)
        except asyncio.CancelledError:
            # Native work cannot be cancelled by abandoning a Python thread.
            # Settle it before the caller releases the pool's native lock.
            try:
                await native
            except Exception:
                pass
            raise
    except ContextLengthExceededError:
        raise
    except Exception as error:
        if is_context_error(str(error)):
            raise ContextLengthExceededError(str(error)) from error
        raise
    finally:
        # Drain any in-flight live chunks in order before returning or emitting terminal chunks.
        for fut in stream_futures:
            try:
                await asyncio.wrap_future(fut)
            except Exception:
                pass
    if not isinstance(result, dict) or type(result.get('done')) is not bool or 'state' not in result:
        raise RuntimeError('native adapter returned an invalid step receipt')
    for data in result.get('chunks', []):
        await emit(data.encode() if isinstance(data, str) else data)
    return result
