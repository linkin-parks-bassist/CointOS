"""Runtime lifecycle observations and subscription-driven execution replacement."""
import contextlib
import json
import time
from pathlib import Path
from . import context, storage as dbs, job_lifecycle, priorities


def current_job(db, subject):
    subject = dbs.get(db, 'ephemera', subject['id']) or subject
    seen = set()
    while subject.get('successor'):
        if subject['id'] in seen:
            raise ValueError('job replacement chain is cyclic')
        seen.add(subject['id'])
        successor = dbs.require(db, 'ephemera', subject['successor'])
        if successor['parent'] != subject['parent'] or successor.get('parent_job') != subject.get('parent_job') or job_lifecycle.job_origin(successor) != job_lifecycle.job_origin(subject):
            raise ValueError('job replacement changed ownership')
        subject = successor
    return subject


def ensure_job_message_inbox(db, job):
    current = current_job(db, job)
    key = 'messages.' + job['id']
    existing = dbs.get(db, 'subscriptions', key)
    if existing is not None:
        existing['execution'] = current['id']
        if current.get('state') == 'deleted':
            existing['enabled'] = False
        return dbs.put(db, 'subscriptions', key, existing)
    if current.get('state') == 'deleted':
        return None
    return dbs.put(db, 'subscriptions', key, {'id': key, 'stream': 'agent.messages', 'type': 'message.sent',
        'target': job['parent'], 'execution': current['id'], 'equals': {'payload.to': job['id']},
        'revive_on_delivery': True, 'enabled': True})


def bind_job_successor(db, old, new, *, exhausted=False):
    if old == new:
        raise ValueError('job replacement chain is cyclic')
    retired = dbs.require(db, 'ephemera', old)
    successor = dbs.require(db, 'ephemera', new)
    if retired['parent'] != successor['parent'] or retired.get('parent_job') != successor.get('parent_job') or job_lifecycle.job_origin(retired) != job_lifecycle.job_origin(successor):
        raise ValueError('job replacement changed ownership')
    if retired.get('successor') not in (None, new):
        raise ValueError('job already has another successor')
    cursor = successor
    seen = {old}
    while cursor.get('successor'):
        if cursor['id'] in seen or cursor['successor'] in seen:
            raise ValueError('job replacement chain is cyclic')
        seen.add(cursor['id'])
        cursor = dbs.require(db, 'ephemera', cursor['successor'])
    target = cursor['id']
    retired['successor'] = new
    if exhausted:
        retired['state'] = 'exhausted'
    dbs.put(db, 'ephemera', old, retired)
    for configured in dbs.objects(db, 'subscriptions'):
        if configured.get('execution') == old:
            configured['execution'] = target
            dbs.put(db, 'subscriptions', configured['id'], configured)


def ensure_subscriptions(db):
    if dbs.get(db, 'streams', 'agent.lifecycle') is None:
        dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
    for kind, query in (
        ('identities', "SELECT body FROM objects WHERE kind='identities' AND COALESCE(json_extract(body, '$.lifecycle_initialized'), 0) != 1"),
        ('ephemera', "SELECT body FROM objects WHERE kind='ephemera' AND COALESCE(json_extract(body, '$.lifecycle_initialized'), 0) = 0"),
    ):
        rows = db.execute(query).fetchall()
        for row in rows:
            subject = json.loads(row['body'])
            ephemeral = kind == 'ephemera'
            origin = job_lifecycle.job_origin(subject) if ephemeral else subject['id']
            original = dbs.get(db, kind, origin) or subject
            if subject.get('lifecycle_initialized'):
                continue
            if original.get('lifecycle_initialized'):
                subject['lifecycle_initialized'] = True
                dbs.put(db, kind, subject['id'], subject)
                continue
            if subject.get('state') == 'deleted' or subject.get('successor'):
                continue
            key = 'exhaustion.' + origin
            if dbs.get(db, 'subscriptions', key) is None:
                equals = {'payload.job': origin, 'payload.kind': 'ephemeral'} if ephemeral else {
                    'payload.identity': origin, 'payload.kind': 'persistent'}
                dbs.put(db, 'subscriptions', key, {'id': key, 'stream': 'agent.lifecycle',
                    'type': 'context.exhausted', 'target': subject['parent'] if ephemeral else origin,
                    'equals': equals, 'action': 'respawn'})
            for record in (original, subject):
                record['lifecycle_initialized'] = True
                dbs.put(db, kind, record['id'], record)


def materialize(db, record, publish):
    actor = dbs.get(db, 'actors', record['owner'])
    if not actor:
        return
    kind, data = record['kind'], record['data']
    if kind == 'request.complete':
        dbs.put(db, 'completed_inputs', data['id'], {'id': data['id']})
    job = dbs.get(db, 'ephemera', record['owner']) if actor['ephemeral'] else None
    # Existing receipts from either old consumer are aliases of the same runtime fact.
    operations = ['runtime-lifecycle:' + str(record['seq']), 'runtime-push:' + str(record['seq']),
                  'runtime-lifecycle:' + kind + ':' + str(record['seq'])]
    existing = db.execute('SELECT id FROM events WHERE operation IN (?,?,?)', operations).fetchone()
    if existing is None:
        event_type = 'context.exhausted' if kind == 'context.exhausted' else 'execution.died' if kind == 'daemon.died' else 'execution.' + kind
        payload = {**data, 'identity': actor['identity'], 'execution': record['owner'],
            'runtime_revision': record['seq'], 'kind': 'ephemeral' if actor['ephemeral'] else 'persistent'}
        if job:
            payload['job'] = job_lifecycle.job_origin(job)
        publish(db, 'agent.lifecycle', event_type, payload, 'runtime', operations[0], at=record['at'])
    if job and kind == 'request.interrupted' and data.get('error'):
        job_lifecycle.publish(db, job, 'inference.failed', publish,
                              {'runtime_revision': record['seq'], 'id': data.get('id'),
                               'reason': 'native_interruption', 'retrying': data.get('retrying', True)})
    if job and kind in ('inference.failed', 'inference.stalled', 'request.failed', 'daemon.failed', 'native.error', 'backend.fallback'):
        job_lifecycle.publish(db, job, kind, publish, {'runtime_revision': record['seq'], **data})
    if job and kind in ('context.exhausted', 'daemon.died'):
        job_lifecycle.publish(db, job, 'exhausted' if kind == 'context.exhausted' else 'died', publish,
                              {'runtime_revision': record['seq'], **data})


async def poll(service, api, publish):
    with dbs.transaction(service['root']) as db:
        ensure_subscriptions(db)
    for kind in ('context.exhausted', 'daemon.died', 'request.complete', 'inference.failed', 'inference.stalled', 'request.failed', 'request.interrupted', 'daemon.failed', 'native.error', 'backend.fallback'):
        with contextlib.closing(dbs.connect(service['root'])) as db:
            cursor = dbs.get(db, 'runtime_cursors', kind) or (
                dbs.get(db, 'runtime_cursors', 'exhaustion') if kind == 'context.exhausted' else None) or {'after': 0}
        records = await api(service, 'events?kind=' + kind + '&after=' + str(cursor['after']))
        with dbs.transaction(service['root']) as db:
            for record in records:
                if record['seq'] <= cursor['after']:
                    continue
                if record['kind'] == kind:
                    materialize(db, record, publish)
                cursor = {'after': record['seq']}
            dbs.put(db, 'runtime_cursors', kind, cursor)


def consume(service, record, publish):
    with dbs.transaction(service['root']) as db:
        ensure_subscriptions(db)
        cursor = dbs.get(db, 'runtime_cursors', 'push') or {'after': 0}
        if record['seq'] <= cursor['after']:
            return False
        materialize(db, record, publish)
        dbs.put(db, 'runtime_cursors', 'push', {'after': record['seq']})
    return True


def settle(service, row, status, error=None):
    with dbs.transaction(service['root']) as db:
        db.execute('UPDATE deliveries SET status=?,error=? WHERE id=?', (status, error, row['id']))


def not_found(error):
    return isinstance(error, ValueError) and str(error).startswith('HTTP 404')


async def retire(service, ident, api):
    try:
        await api(service, 'instances/' + ident + '/stop', {})
    except Exception as error:
        if not_found(error):
            return
        try:
            instance = await api(service, 'instances/' + ident)
        except Exception as inspect_error:
            if not_found(inspect_error):
                return
            raise error from inspect_error
        if instance['state'] not in ('stopped', 'deleted', 'failed', 'complete', 'cancelled'):
            raise


async def respawn(service, row, event, subscription, api, spawn, binding, execution):
    if event['publisher'] != 'runtime' or event['type'] != 'context.exhausted':
        return settle(service, row, 'undeliverable', 'respawn requires runtime exhaustion')
    if subscription.get('enabled') is False:
        return settle(service, row, 'cancelled', 'respawn subscription disabled')
    old = event['payload']['execution']
    ephemeral = event['payload']['kind'] == 'ephemeral'
    with contextlib.closing(dbs.connect(service['root'])) as db:
        identity = dbs.get(db, 'identities', row['target'])
        receipt = dbs.get(db, 'respawns', event['id']) or {}
        job = dbs.get(db, 'ephemera', old) if ephemeral else None
    if receipt.get('state') == 'accepted':
        return settle(service, row, 'accepted')
    if not identity or identity['state'] == 'deleted':
        if receipt.get('execution'):
            await retire(service, receipt['execution'], api)
        return settle(service, row, 'cancelled', 'identity deleted')
    if identity['state'] != 'active':
        raise ValueError('identity hold prevents replacement; exhaustion retained')
    if ephemeral and not job:
        return settle(service, row, 'undeliverable', 'ephemeral job not found')
    if receipt.get('state') != 'bound':
        superseded = (
            (not ephemeral and identity['instance'] != old)
            or (ephemeral and (job['parent'] != identity['id']
                               or job.get('successor') not in (None, receipt.get('execution'))))
        )
        if superseded:
            if receipt.get('execution') and receipt['execution'] != identity['instance']:
                await retire(service, receipt['execution'], api)
            return settle(service, row, 'cancelled', 'exhaustion superseded by another execution')
    continuation = receipt.get('continuation') or ('Replacement event: context.exhausted. Predecessor execution: '
        + old + '. Its transcript and unfinished inputs are available through read_previous_transcript.')

    if receipt.get('state') != 'bound':
        old_instance = await api(service, 'instances/' + old)
        if old_instance['state'] == 'paused':
            raise ValueError('execution hold prevents replacement')
        if not old_instance.get('exhausted') and old_instance['state'] != 'exhausted':
            if old_instance['state'] in ('stopped', 'deleted'):
                return settle(service, row, 'cancelled', 'execution stopped without exhaustion')
            raise ValueError('runtime has not retired this execution for exhaustion')
        private = identity['definition'].get('privacy', {}).get('diagnostics') is False
        origin = job_lifecycle.job_origin(job) if ephemeral else None
        folder = service['root']/'ephemera'/origin if ephemeral else context.identity_directory(service['root'], identity)
        path = folder / 'previous' / (old + '.json')
        pending = await api(service, 'instances/' + old + '/requests') if not private else []
        if not private:
            try:
                transcript = await api(service, 'instances/' + old + '/transcript')
            except Exception as error:
                if not not_found(error):
                    raise
                transcript = {'format': 'unavailable', 'warning': 'predecessor transcript unavailable'}
                continuation += ' Warning: predecessor transcript was unavailable; inspect unfinished_inputs.'
            transcript['unfinished_inputs'] = [r for r in pending if r['state'] not in ('complete', 'cancelled')]
            context.atomic(path, json.dumps(transcript, ensure_ascii=False, indent=2) + '\n')
        if ephemeral:
            with contextlib.closing(dbs.connect(service['root'])) as db:
                station = dbs.require(db, 'stations', job.get('station', identity['station']))
            original = next((r for r in pending if r['id'] == job['request']), job.get('input', {}))
            text = original.get('text') or receipt.get('original_text')
            if not isinstance(text, str):
                raise ValueError('ephemeral original request text unavailable')
            new = receipt.get('execution') or execution(service, 'ephemeral:' + identity['id'] + ':respawn:' + event['id'])
            compaction = old_instance.get('compaction', True)
        else:
            config, _ = context.configuration(context.identity_directory(service['root'], identity), service['config'].get('global_tree'))
            compaction = receipt.get('compaction', config.get('compaction', identity.get('compaction', True)))
            new = receipt.get('execution') or execution(service, 'respawn:' + event['id'])
        previous = {'execution': old, 'identity': identity['id'], 'path': None if private else str(path),
            'native': private, 'authorized_execution': new if ephemeral else None, 'job_origin': origin,
            'kind': 'ephemeral' if ephemeral else 'persistent'}
        with dbs.transaction(service['root']) as db:
            receipt.update(id=event['id'], execution=new, previous=old, state='creating',
                           compaction=compaction, continuation=continuation)
            if ephemeral:
                receipt['original_text'] = text
            else:
                dbs.put(db, 'actors', new, {'execution': new, 'identity': identity['id'], 'ephemeral': False})
            dbs.put(db, 'respawns', event['id'], receipt)
            dbs.put(db, 'previous_transcripts', old, previous)
        if ephemeral:
            options = job.get('options', {})
            controls = {**options.get('policy', {}), **{k: options[k] for k in
                ('priority', 'weight', 'instructions', 'parent_knowledge', 'notify_parent', 'agent_tools') if k in options}, 'compaction': compaction}
            if options.get('station') and 'tools' in options['station']:
                controls['tools'] = options['station']['tools']
            with contextlib.closing(dbs.connect(service['root'])) as db:
                evaluation = dbs.get(db, 'evaluations', old)
                if evaluation and evaluation.get('outcome') != 'pending':
                    evaluation = None
            child = await spawn(service, identity['id'], text + '\n' + continuation, 'respawn:' + event['id'],
                station_id=job.get('station'), backend=old_instance['backend'], previous=old, configuration=controls,
                include_history=job.get('include_history', False), condition=job.get('condition'),
                event=job.get('candidate'), evaluation=evaluation, parent_job=job.get('parent_job'))
            new = child['id']
        else:
            try:
                await api(service,'instances/'+new+'/status')
            except Exception as error:
                if not not_found(error):raise
                with contextlib.closing(dbs.connect(service['root'])) as db:
                    station=dbs.require(db,'stations',identity['station'])
                body = {'id': new, 'backend': identity['backend'], 'station': binding(service, station, new, context.identity_knowledge(service['root'], identity)),
                    'compaction': compaction, 'priority': identity['definition'].get('priority', 0),
                    'weight': priorities.identity(service['config'], identity['definition']), 'title': identity['definition'].get('name', identity['id'])}
                if 'privacy' in identity['definition']:
                    body['privacy'] = identity['definition']['privacy']
                try:
                    await api(service, 'instances', body)
                except ValueError as create_error:
                    if not str(create_error).startswith('HTTP 409'):raise
                    # A concurrent create may have won. Its canonical execution
                    # survives current profile/tool binding changes.
                    await api(service,'instances/'+new+'/status')
        with dbs.transaction(service['root']) as db:
            previous['authorized_execution'] = new if ephemeral else None
            dbs.put(db, 'previous_transcripts', old, previous)
            if ephemeral:
                bind_job_successor(db,old,new,exhausted=True)
                old_eval = dbs.get(db, 'evaluations', old)
                if old_eval and old_eval.get('outcome') == 'pending':
                    old_eval.update(outcome='superseded', successor=new)
                    dbs.put(db, 'evaluations', old, old_eval)
                exhaustion = dbs.get(db, 'subscriptions', 'exhaustion.' + origin)
                if exhaustion and 'payload.execution' in exhaustion.get('equals', {}):
                    exhaustion['equals'] = {'payload.job': origin, 'payload.kind': 'ephemeral'}
                    dbs.put(db, 'subscriptions', exhaustion['id'], exhaustion)
            else:
                identity = dbs.require(db, 'identities', identity['id']); identity.update(instance=new, compaction=compaction)
                dbs.put(db, 'identities', identity['id'], identity)
            receipt.update(execution=new, state='bound'); dbs.put(db, 'respawns', event['id'], receipt)

    new = receipt['execution']
    with contextlib.closing(dbs.connect(service['root'])) as db:
        current = dbs.get(db, 'identities', identity['id'])
    if not current or current['state'] == 'deleted':
        await retire(service, new, api)
        await retire(service, old, api)
        return settle(service, row, 'cancelled', 'identity deleted during replacement')
    if current['state'] != 'active':
        await api(service, 'instances/' + new + '/pause', {})
        with dbs.transaction(service['root']) as db:
            receipt['paused_for_hold'] = True; dbs.put(db, 'respawns', event['id'], receipt)
        raise ValueError('identity hold retained during replacement')
    if receipt.get('paused_for_hold'):
        instance = await api(service, 'instances/' + new)
        if instance['state'] == 'paused':
            await api(service, 'instances/' + new + '/resume', {})
        receipt.pop('paused_for_hold')
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'respawns', event['id'], receipt)
    if not ephemeral:
        admission = receipt.get('input')
        if admission is None:
            with contextlib.closing(dbs.connect(service['root'])) as db:
                projection = context.packet(context.identity_directory(service['root'], current), current['definition'],
                                            dbs.events(db), event, service['config'].get('global_tree'))
            projection['text'] += '\n' + continuation
            admission = {'id': 'respawn_' + event['id'], 'mode': 'inject', **projection}
            with dbs.transaction(service['root']) as db:
                receipt['input'] = admission; dbs.put(db, 'respawns', event['id'], receipt)
        await api(service, 'instances/' + new + '/inputs', admission)
    await retire(service, old, api)
    with dbs.transaction(service['root']) as db:
        receipt.update(state='accepted'); receipt.pop('original_text', None)
        dbs.put(db, 'respawns', event['id'], receipt)
        db.execute("UPDATE deliveries SET status='accepted',error=NULL WHERE id=?", (row['id'],))


async def maybe_rollover_context(service, owner, request_id, api, binding, execution):
    """Proactive turn-yield context flush & clean reset when usage >= context_reset_threshold."""
    with contextlib.closing(dbs.connect(service['root'])) as db:
        actor = dbs.get(db, 'actors', owner)
        if not actor or actor.get('ephemeral'):
            return None
        identity = dbs.get(db, 'identities', actor['identity'])
        if not identity or identity.get('state') != 'active' or identity.get('instance') != owner:
            return None
        station = dbs.get(db, 'stations', identity['station'])
        if not station:
            return None
        reset_state = dbs.get(db, 'context_resets', identity['id'])
    folder = context.identity_directory(service['root'], identity)
    config, instructions = context.configuration(folder, service['config'].get('global_tree'))
    threshold = config.get('context_reset_threshold')
    if threshold is None:
        return None

    async def rollover():
        compaction = config.get('compaction', identity.get('compaction', False))
        new_id = execution(service, 'reset:' + identity['id'] + ':' + (request_id or str(time.time_ns())))
        payload = {
            'id': new_id,
            'backend': identity['backend'],
            'station': binding(service, station, new_id, context.identity_knowledge(service['root'], identity), lineage=[identity['id']]),
            'compaction': compaction,
            'priority': identity['definition'].get('priority', 0),
            'weight': priorities.identity(service['config'], identity['definition']),
            'title': identity['id'][:1].upper() + identity['id'][1:],
            **({'privacy': identity['definition']['privacy']} if 'privacy' in identity['definition'] else {}),
        }
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'actors', new_id, {'execution': new_id, 'identity': identity['id'], 'ephemeral': False})
        await api(service, 'instances', payload)
        with dbs.transaction(service['root']) as db:
            current = dbs.require(db, 'identities', identity['id'])
            current.update(instance=new_id, compaction=compaction)
            dbs.put(db, 'identities', current['id'], current)
            db.execute("DELETE FROM objects WHERE kind='context_resets' AND id=?", (identity['id'],))
        await retire(service, owner, api)
        return {'action': 'rolled_over', 'previous': owner, 'execution': new_id}

    # Phase 2: Pre-reset flush turn just finished.
    if (
        isinstance(reset_state, dict)
        and reset_state.get('instance') == owner
        and reset_state.get('phase') == 'flushing'
        and request_id
        and reset_state.get('flush_request') == request_id
    ):
        return await rollover()

    # Already flushing this instance; wait for the flush turn to complete.
    if isinstance(reset_state, dict) and reset_state.get('instance') == owner and reset_state.get('phase') == 'flushing':
        return None

    status = await api(service, 'instances/' + owner + '/status')
    busy = any(r.get('state') in ('queued', 'running') for r in status.get('requests', []))
    telemetry = await api(service, 'telemetry') or {}
    native = ((telemetry.get('instances') or {}).get(owner) or {})
    native_active = bool(native.get('active'))
    # Request-mode local engines report completed usage through the scheduler's
    # owner cache. Step engines also expose the last live prompt components.
    native_used = max(
        native.get('last_total_tokens') or 0,
        native.get('prompt_tokens') or 0,
        (native.get('last_cache_tokens') or 0) + (native.get('last_prefill_tokens') or 0),
    )
    if native_used:
        used = native_used
    else:
        metrics_snap = await api(service, 'metrics') or {}
        latest = ((metrics_snap.get('instances') or {}).get(owner) or {}).get('tokens', {}).get('latest') or {}
        used = latest.get('total_tokens') or ((latest.get('prompt_tokens') or 0) + (latest.get('completion_tokens') or 0))
    backends = await api(service, 'backends') or {}
    backend_cfg = backends.get(identity['backend']) or {}
    ctx_limit = backend_cfg.get('context') or 131072
    # Keep usage percentages comparable with OpenCode; apply the engine's
    # output reservation as a separate safety ceiling.
    limit = ctx_limit
    prompt_limit = ctx_limit - (backend_cfg.get('output') or 0)
    if not used or limit <= 0:
        return None
    ratio = used / float(limit)
    near_ceiling = used + 4096 >= prompt_limit

    # A continuous native tool loop never becomes idle, so it can never reach
    # the flush below. Ask it to save and yield while headroom remains; the
    # scheduler injects this at the next non-tool output boundary. The full
    # event payload stays held by the delivery guard, so no queued work is lost.
    if busy or native_active:
        if ratio < threshold and not near_ceiling:
            return None
        now = time.time()
        repeat = float(service.get('config', {}).get(
            'context_pressure_repeat_seconds', 30.0 if near_ceiling else 120.0))
        if (isinstance(reset_state, dict) and reset_state.get('instance') == owner
                and reset_state.get('phase') == 'yielding'
                and now - float(reset_state.get('at') or 0) < repeat):
            return None
        pct = int(round(ratio * 100))
        if near_ceiling:
            text = (
                f"Context usage is at {pct}% ({used}/{limit} tokens), close to the hard limit. "
                "Do not start another tool call. Save durable facts, active work state and open threads "
                "to your knowledge tree now, then yield this turn with a brief reply."
            )
        else:
            thresh_pct = int(round(threshold * 100))
            text = (
                f"Context usage reached {pct}% ({used}/{limit} tokens, reset threshold {thresh_pct}%). "
                "Stop starting new work. Finish the current step, save durable facts, active work state "
                "and open threads to your knowledge tree, then yield this turn with a brief reply. "
                "Queued events are held until your context resets cleanly."
            )
        notice_id = 'ctxpressure_' + dbs.digest([owner, int(now), used])[:24]
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'context_resets', identity['id'], {
                'id': identity['id'],
                'instance': owner,
                'phase': 'yielding',
                'yield_request': notice_id,
                'ratio': round(ratio, 4),
                'used_tokens': used,
                'context_limit': limit,
                'at': now,
            })
        await api(service, 'instances/' + owner + '/inputs', {
            'id': notice_id, 'mode': 'inject', 'text': text,
        })
        return {'action': 'yield_requested', 'ratio': ratio, 'yield_request': notice_id}

    if near_ceiling:
        return await rollover()
    if ratio < threshold:
        return None

    flush_req_id = 'ctxflush_' + dbs.digest([owner, request_id or str(int(time.time()))])[:24]
    pct = int(round(ratio * 100))
    thresh_pct = int(round(threshold * 100))
    flush_text = (
        f"Context usage reached {pct}% ({used}/{limit} tokens, reset threshold {thresh_pct}%). "
        "Before your context resets cleanly to a fresh session (retaining your startup prompt and recent message history), "
        "jot down any durable facts, active work state, or open threads in your personal knowledge tree. "
        "Do not send Telegram messages unless genuinely needed. Reply briefly once saved."
    )
    continuation = context.validate_continuation_seconds(
        config.get('continuation_seconds', context.DEFAULT_CONTINUATION_SECONDS)
    )
    with dbs.transaction(service['root']) as db:
        dbs.put(db, 'context_resets', identity['id'], {
            'id': identity['id'],
            'instance': owner,
            'phase': 'flushing',
            'flush_request': flush_req_id,
            'ratio': round(ratio, 4),
            'used_tokens': used,
            'context_limit': limit,
            'at': time.time(),
        })
    await api(service, 'instances/' + owner + '/inputs', {
        'id': flush_req_id,
        'mode': 'queue',
        'text': flush_text,
        'context': {
            'version': 1,
            'instructions': instructions,
            'history': [],
            'wake': '',
            'preserve_native_history': continuation <= 0,
            'continuation_seconds': continuation,
        },
    })
    return {'action': 'flush_queued', 'ratio': ratio, 'flush_request': flush_req_id}
