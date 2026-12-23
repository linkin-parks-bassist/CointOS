"""Promote native failures to content-free durable lifecycle and recovery facts."""
import contextlib
import time
from . import store, model, inference_health, client, cache_snapshots


def inbox_delivered(db, instance, event):
    """Mark a mid-turn steered request delivered once OpenCode drains its native inbox."""
    if event.get('type') != 'session.inbox.delivered':
        return False
    data = event.get('data') or event.get('properties') or {}
    inbox_id = data.get('inboxID') if isinstance(data, dict) else None
    if not isinstance(inbox_id, str) or not inbox_id:
        return False
    updated = False
    for meta in store.pending_request_metadata(db, instance['id']):
        if meta.get('state') not in ('queued', 'running') or meta.get('native_inbox') == 'delivered':
            continue
        if client.native_message_id(meta['id']) == inbox_id:
            req = store.get(db, 'requests', meta['id'])
            if req is not None and req.get('native_inbox') != 'delivered':
                req['native_inbox'] = 'delivered'
                store.put(db, 'requests', req['id'], req)
                updated = True
    return updated


def turn_complete(db, instance, event):
    """Publish a content-free native yield even when no scheduler input exists."""
    data = event.get('data') or event.get('properties') or {}
    if event.get('type') not in ('session.execution.succeeded', 'session.idle') and not (
        event.get('type') == 'session.status' and (data.get('status') or {}).get('type') == 'idle'
    ):
        return False
    if instance.get('driver') == 'external' or instance.get('state') in ('paused', 'stopped', 'deleted', 'exhausted', 'complete'):
        return False
    key = store.digest([instance['id'], instance.get('session'), event.get('id')]) if event.get('id') else None
    if key and store.get(db, 'native_yields', key):
        return False
    if key:
        store.put(db, 'native_yields', key, {'instance': instance['id']})
    store.emit(db, instance['id'], 'native.turn.complete', {'id': event.get('id')})
    return True


def _is_tool_failure(event, error):
    """A failed tool call is a normal agent outcome, not an inference failure."""
    if event.get('type') == 'session.tool.failed':
        return True
    if isinstance(error, dict):
        kind = str(error.get('type') or error.get('name') or '').lower()
        if kind.startswith('tool'):
            return True
    return False


def event_failure(event):
    data = event.get('data') or event.get('properties') or {}
    if not isinstance(data, dict):return None, None
    info = data.get('info') or data.get('message') or {}
    if not isinstance(info, dict):info = {}
    session = data.get('sessionID') or info.get('sessionID')
    # Subscribe to execution failure contracts, never arbitrary message/tool errors.
    if event.get('type') not in ('session.error', 'session.execution.failed'):
        return session, None
    error = data.get('error') or info.get('error')
    if not error:
        error = {'message': 'native execution failed'}
    if error and _is_tool_failure(event, error):
        return session, None
    return session, error


def failure(db, instance, error, *, request=None, native_type='native.error', message=None, terminal=True):
    """No transcript/error payload crosses the lifecycle/sidecar boundary."""
    instance = store.require(db, 'instances', instance['id'])
    serialized = store.canonical(error)
    reason = 'context_limit' if model.is_context_error(error) or model.is_context_error(serialized) else inference_health.category(serialized)
    if reason in ('interrupted', 'instance_unavailable'):return False
    if terminal and reason == 'context_limit' and instance.get('exhausted'):return False
    if (terminal and reason == 'access_refused' and instance.get('credential_lease')
            and request and request == instance.get('active_request')
            and instance['state'] not in ('paused', 'stopped', 'deleted', 'complete', 'exhausted')):
        pending = store.get(db, 'requests', request)
        if pending and pending['state'] in ('running', 'interrupted') and pending.get('credential_refresh_attempts', 0) < 2:
            # The worker owns the retry. Preserve the cause even if native wait
            # returns a generic error, without declaring a failed backend yet.
            if pending.get('inference_failure') != reason:
                pending.update(last_error=serialized, inference_failure=reason)
                store.put(db, 'requests', request, pending)
                store.emit(db, instance['id'], 'credential.renewal_needed', {'id': request, 'backend': instance['backend']})
            return True
    key = store.digest([instance['id'], instance.get('session'), request, message, reason, serialized])
    # A recoverable gateway rejection must not consume the terminal receipt
    # when native recovery later reports the very same error.
    if not terminal and reason == 'context_limit':
        key = store.digest(['gateway.context_rejected', key])
    if store.get(db, 'native_failures', key):return False
    store.put(db, 'native_failures', key, {'instance': instance['id'], 'reason': reason})
    details = {'id': request, 'backend': instance['backend'], 'reason': reason,
               'native_type': native_type, 'retrying': reason == 'inference_error'}
    store.emit(db, instance['id'], 'native.error', details)
    store.emit(db, instance['id'], 'inference.failed', details)
    if terminal and reason in ('access_refused', 'model_unavailable', 'invalid_request') and instance.get('driver') != 'external' and instance.get('state') not in ('stopped', 'deleted', 'complete', 'exhausted'):
        # Native failures may occur outside a scheduler input or be hidden by a
        # generic wait error. Persist the gate at the original failure boundary.
        current = store.require(db, 'instances', instance['id'])
        current['inference_blocked'] = True
        if current['state'] != 'paused':current['state'] = 'failed'
        store.put(db, 'instances', current['id'], current)
        pending = store.get(db, 'requests', request) if request else None
        inference_health.failure(db, current, pending or {'id': request}, serialized)
        if pending:
            pending.update(state='failed', last_error=serialized)
            pending.pop('retry_at', None)
            store.put(db, 'requests', pending['id'], pending)
    if terminal and reason == 'context_limit' and instance.get('driver') != 'external' and instance.get('state') not in ('paused', 'stopped', 'deleted', 'complete'):
        exhaust(db, instance['id'], request)
    return True


def exhaust(db, ident, request, *, transcript_available=None):
    """Commit terminal native exhaustion once across observation and wait recovery."""
    current = store.require(db, 'instances', ident)
    if current.get('exhausted') or current['state'] == 'complete':
        return
    current['exhausted'] = True
    if current['state'] not in ('paused', 'stopped', 'deleted'):
        current['state'] = 'exhausted'
    current.pop('active_request', None)
    store.put(db, 'instances', ident, current)
    for pending in store.instance_requests(db, ident, states=('running', 'queued', 'interrupted', 'failed')):
        pending.update(state='exhausted', completed_at=time.time())
        pending.pop('retry_at', None)
        store.put(db, 'requests', pending['id'], pending)
        store.emit(db, ident, 'request.exhausted', {'id': pending['id']})
    details = {'request': request, 'reason': 'context_limit', 'session': current.get('session')}
    if transcript_available is not None:
        details['transcript_available'] = transcript_available
    store.emit(db, ident, 'context.exhausted', details)
    store.emit(db, ident, 'instance.exhausted', {'id': ident})


def drain(service, after, limit=256, *, reader=None):
    """Promote outputs from retained older workers without restarting them."""
    with (contextlib.nullcontext(reader) if reader is not None else contextlib.closing(store.reader(service['root']))) as db:
        rows = db.execute(
            "SELECT seq,owner,kind,body FROM events WHERE kind IN ('output','native.turn.complete') AND seq>? ORDER BY seq LIMIT ?",
            (after, limit),
        ).fetchall()
    if not rows:
        return after, 0
    with store.transaction(service['root']) as db:
        for row in rows:
            if row['kind'] == 'native.turn.complete':
                current = cache_snapshots.instance_metadata(db, row['owner'])
                if current and cache_snapshots.supported(service, current):
                    cache_snapshots.request(db, current, row['seq'])
                continue
            import json
            event = json.loads(row['body']).get('output', {})
            if not isinstance(event,dict):continue
            session,error = event_failure(event)
            current = store.get(db,'instances',row['owner'])
            if current and session == current.get('session') and error:
                failure(db,current,error,request=current.get('active_request'),
                        native_type='native.error',message=(event.get('data',{}).get('info') or {}).get('id'))
            elif current and session == current.get('session'):
                inbox_delivered(db,current,event)
                turn_complete(db,current,event)
        after=rows[-1]['seq']
        store.put(db,'native_event_cursor','push',{'after':after})
    return after,len(rows)


async def follow(service):
    import asyncio
    from . import lifecycle_push
    watcher=lifecycle_push.get_watcher(service)
    reader = store.reader(service['root'], check_same_thread=False)
    dirty=watcher.subscribe()
    try:
        with store.transaction(service['root']) as db:
            saved=store.get(db,'native_event_cursor','push')
            after=saved['after'] if saved else int(db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0])
            if saved is None:store.put(db,'native_event_cursor','push',{'after':after})
        while not service.get('closing'):
            dirty.clear()
            after,count=await store.background(drain,service,after,reader=reader)
            if count:
                cache_snapshots.schedule_pending(service)
            if count==256:continue
            await dirty.wait()
    finally:
        watcher.unsubscribe(dirty)
        reader.close()
