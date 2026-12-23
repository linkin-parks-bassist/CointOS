"""Durable inference outcomes; advertised models are not proof of availability."""
import contextlib
import json
import re
import time
import urllib.request
from . import store

RETRY_AFTER_PATTERN = re.compile(r"""['"]?retryAfterMs['"]?\s*:\s*(\d+)""")


def retry_after_seconds(error):
    """Seconds the provider asked us to wait before retrying this error."""
    match = RETRY_AFTER_PATTERN.search(str(error))
    if not match:
        return 0.0
    try:
        return max(0.0, int(match.group(1)) / 1000.0)
    except (TypeError, ValueError):
        return 0.0


def category(error):
    text = str(error).lower()
    if any(term in text for term in (
        'model unavailable', 'model not found', 'model_not_found',
        'unknown model', 'providermodelnotfound',
        'model_not_available_for_integrator', 'model_not_available',
        'model is not available', 'model_not_supported', 'model is not supported',
    )):
        return 'model_unavailable'
    # CointOS rejects requests to a paused/stopped instance with this exact
    # 403. It is lifecycle enforcement from the scheduler, not an expired
    # provider login, so it must not mark the shared backend unavailable or
    # turn the retained request into a terminal failure. The pause is
    # preserved and the worker resumes the request after an explicit resume.
    if 'instance is unavailable' in text:
        return 'instance_unavailable'
    if any(term in text for term in ('provider.auth', 'unauthorized', 'authentication', 'invalid_api_key', 'invalid api key', 'permission denied', 'access denied',
                                     'sign-in has expired', 'sign in has expired', 'sign-in was revoked',
                                     'invalid_grant', 'refresh_token_reused', 'refresh token has already been used')):
        return 'access_refused'
    # A provider's explicit schema rejection cannot heal by replaying the same
    # retained history. Do not classify arbitrary HTTP 400s or tool errors here.
    if any(term in text for term in ('provider.invalid-request', 'invalid_request_body')):
        return 'invalid_request'
    # Text-only backends deterministically refuse replayed image content. The
    # transport strips images and retries once; if the refusal survives that,
    # replaying the same history cannot help and must not loop.
    if any(term in text for term in ('does not support image input', 'does not accept image input')):
        return 'invalid_request'
    if 'stall_timeout' in text:
        return 'stall_timeout'
    # An OpenCode abort is a deliberate cancellation (session revert, operator
    # stop), not evidence that the backend failed. It must not mark the model
    # unavailable or raise an inference failure.
    # 'turn interrupted' covers native history that ended in a cancellation
    # without a readable error payload; that branch is only reached after the
    # runtime reports the turn interrupted.
    if any(term in text for term in ("'type': 'aborted'", '"type": "aborted"',
                                     'step interrupted', 'turn interrupted')):
        return 'interrupted'
    return 'inference_error'


def failure(db, instance, request, error, *, retrying=None):
    reason = category(error)
    backend = instance['backend']
    now = time.time()
    if reason in ('interrupted', 'instance_unavailable'):
        # Deliberate cancellation or instance lifecycle gate: the worker owns
        # resume and no backend failed.
        return False
    retrying = reason == 'inference_error' if retrying is None else retrying
    # Every error is observable, even if the native worker retries it. Coalesce
    # identical retries per input, but preserve distinct failure categories.
    if request.get('inference_failure') != reason:
        store.emit(db, instance['id'], 'inference.failed', {
            'id': request['id'], 'backend': backend, 'reason': reason,
            'retrying': retrying})
    request['inference_failure'] = reason
    store.put(db, 'backend_health', backend, {
        'backend': backend, 'available': False, 'reason': reason,
        'checked_at': now, 'retry_at': now + max(300.0, retry_after_seconds(error))})
    return not retrying


def success(db, instance):
    store.put(db, 'backend_health', instance['backend'], {
        'backend': instance['backend'], 'available': True, 'checked_at': time.time()})


def advertised(root, backends):
    with contextlib.closing(store.reader(root)) as db:
        health = {item['backend']: item for item in store.all_records(db, 'backend_health')}
    now = time.time()
    advertised = dict(backends)
    for name, info in backends.items():
        observation = health.get(name)
        if observation is None:
            continue
        available = observation['available']
        if not available and now >= observation.get('retry_at', 0):
            available = None
        advertised[name] = {
            **info, 'available': available,
            'availability': {**observation, 'available': available,
                             'last_observed_available': observation['available']},
        }
    return advertised


# Native providers that deliver encrypted reasoning emit discrete reasoning
# items instead of text deltas. Each item is still live generation.
STREAM_PROGRESS_TYPES = frozenset({
    'session.reasoning.delta', 'session.text.delta',
    'session.reasoning.started', 'session.reasoning.ended',
})
DELTA_PROGRESS_TYPES = frozenset({'session.reasoning.delta', 'session.text.delta'})


def record_stream_progress(db, instance, event, *, min_interval=0):
    """Retain a content-free receipt for actual streamed generation, even without diagnostics."""
    data = event.get('data') or {}
    kind = event.get('type')
    if (kind not in STREAM_PROGRESS_TYPES
            or not isinstance(data, dict) or data.get('sessionID') != instance.get('session')):
        return
    if kind in DELTA_PROGRESS_TYPES:
        if not isinstance(data.get('delta'), str) or not data['delta']:
            return
    now = time.time()
    if min_interval and kind in DELTA_PROGRESS_TYPES:
        previous = store.get(db, 'native_progress', instance['id']) or {}
        if (previous.get('session') == instance['session']
                and previous.get('request') == instance.get('active_request')
                and 0 <= now - previous.get('at', 0) < min_interval):
            return
    store.put(db, 'native_progress', instance['id'], {
        'at': now,
        'session': instance['session'], 'request': instance.get('active_request'),
        'event': event.get('id') or store.digest(event)})


def stream_progress(db, instance, request):
    receipt = store.get(db, 'native_progress', instance['id'])
    if (receipt and receipt.get('session') == instance.get('session')
            and receipt.get('request') == request['id']):
        return receipt.get('event')
    return None


def queued_behind_local_job(scheduler_url, token, owner, *, timeout=2.0, fetcher=None):
    """True when the shared local engine is serving another owner while owner is queued."""
    if not scheduler_url or not owner:
        return False
    url = scheduler_url.rstrip('/') + '/telemetry'
    try:
        if fetcher is not None:
            data = fetcher(url, token, timeout)
        else:
            headers = {'Authorization': f'Bearer {token}'} if token else {}
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                data = json.loads(resp.read().decode('utf-8', errors='replace'))
    except Exception:
        return False
    requests = data.get('requests') if isinstance(data, dict) else None
    if not isinstance(requests, list):
        return False
    owner_queued = False
    owner_active = False
    other_active = False
    for item in requests:
        if not isinstance(item, dict):
            continue
        active = bool(item.get('reading') or item.get('executing') or item.get('decoding'))
        if item.get('instance') == owner:
            if active:
                owner_active = True
            else:
                owner_queued = True
        elif active:
            other_active = True
    return owner_queued and not owner_active and other_active


def native_prefill_progress(scheduler_url, token, owner, *, timeout=2.0, fetcher=None):
    """Return the owner's prefill cursor while the engine is actively prefilling it.

    Long prompts spend minutes processing prompt tokens without emitting any
    session history or stream delta. That is real forward progress, not a
    silent wait, so the watchdog must see the cursor advance instead of
    mistaking healthy prefill for a native wedge.
    """
    if not scheduler_url or not owner:
        return None
    url = scheduler_url.rstrip('/') + '/telemetry'
    try:
        if fetcher is not None:
            data = fetcher(url, token, timeout)
        else:
            headers = {'Authorization': f'Bearer {token}'} if token else {}
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                data = json.loads(resp.read().decode('utf-8', errors='replace'))
    except Exception:
        return None
    instances = data.get('instances') if isinstance(data, dict) else None
    item = instances.get(owner) if isinstance(instances, dict) else None
    if not isinstance(item, dict) or not (item.get('reading') or item.get('executing')):
        return None
    position = item.get('prefill_position')
    if isinstance(position, bool) or not isinstance(position, int) or position <= 0:
        return None
    return position


def declared_tool_running(db, owner, *, since=None, until=None):
    """Return True while `owner` has an open tool call inside its declared timeout.

    The native harness emits `session.tool.called` with the caller's
    `input.timeout` in milliseconds and `session.tool.success`/`failed` when
    that call ends. A long bounded call is active work, not a silent wedge,
    until its declared timeout expires. Calls without a declared timeout or
    already past it remain alertable and abortable.
    """
    if not isinstance(owner, str) or not owner:
        return False
    query = (
        "SELECT at, json_extract(body, '$.output.type'), "
        "json_extract(body, '$.output.data.id'), "
        "json_extract(body, '$.output.data.input.timeout') "
        "FROM events WHERE owner=? AND kind='output' "
        "AND json_extract(body, '$.output.type') IN "
        "('session.tool.called','session.tool.success','session.tool.failed') "
    )
    params = [owner]
    if since is not None:
        query += "AND +at>=? "
        params.append(float(since))
    if until is not None:
        query += "AND +at<=? "
        params.append(float(until))
    query += "ORDER BY seq DESC LIMIT 4000"
    try:
        rows = db.execute(query, params).fetchall()
    except Exception:
        return False
    pending = {}
    for at, event_type, call_id, timeout in reversed(rows):
        if not isinstance(at, (int, float)) or isinstance(at, bool) or not isinstance(call_id, str):
            continue
        if event_type == 'session.tool.called':
            seconds = (
                float(timeout) / 1000.0
                if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0
                else None
            )
            pending[call_id] = (float(at), seconds)
        elif event_type in ('session.tool.success', 'session.tool.failed'):
            pending.pop(call_id, None)
    if not pending:
        return False
    now = time.time() if until is None else float(until)
    return any(seconds is not None and (now - started) < seconds for started, seconds in pending.values())


class ProgressWatchdog:
    """Track silent native waits: report once at seconds, and abort once at abort_seconds."""
    def __init__(self, seconds=300, *, abort_seconds=None, now=None):
        self.seconds = max(1, float(seconds))
        self.abort_seconds = None if abort_seconds is None else max(self.seconds, float(abort_seconds))
        self.changed_at = time.monotonic() if now is None else now
        self.signature = None
        self.progress = None
        self.reported = False
        self.aborted = False

    def hold(self, *, now=None):
        """Record bounded activity (such as a declared tool call) without inventing generation."""
        self.changed_at = time.monotonic() if now is None else now
        self.reported = False
        self.aborted = False

    def observe(self, signature, *, progress=None, waiting=False, now=None):
        now = time.monotonic() if now is None else now
        advanced = progress is not None and progress != self.progress
        if progress is not None:
            self.progress = progress
        if waiting or signature != self.signature or advanced:
            self.signature, self.changed_at, self.reported, self.aborted = signature, now, False, False
        if not waiting and not self.reported and now - self.changed_at >= self.seconds:
            self.reported = True
            return True
        return False

    def should_abort(self, *, waiting=False, now=None):
        if self.abort_seconds is None or waiting or self.aborted:
            return False
        now = time.monotonic() if now is None else now
        if now - self.changed_at >= self.abort_seconds:
            self.aborted = True
            return True
        return False
