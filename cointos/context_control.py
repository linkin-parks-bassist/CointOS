"""One authority for context pressure, delivery holds and handoffs."""
import contextlib
import json
import time
from . import context, disclosure, storage as dbs, priorities


CONTINUE = ('Continue unfinished work from your knowledge tree and recent events. '
            'Read your current plan and verify completed effects before continuing.')
HELD = frozenset({'draining', 'requested', 'creating', 'bound'})
DEFAULT_WINDOW = 131072
# A refresh notice is itself an outstanding request, so its own completion
# cannot be the condition for completing it. Once the runtime has failed that
# turn twice and the committed history has stopped growing for this long, the
# execution can no longer yield and the committed handoff must take over.
ROLLOVER_STALL_SECONDS = 60.0


def _cannot_yield(record, request, *, now=None, stall=None):
    """True when waiting for the refresh notice's own turn to end cannot help."""
    if int((request or {}).get('attempts') or 0) < 2:
        return False
    observed = record.get('observed') or {}
    last = float(observed.get('at') or record.get('at') or 0)
    return (time.time() if now is None else now) - last >= (
        ROLLOVER_STALL_SECONDS if stall is None else stall)


def local_job(job):
    return bool(job and job.get('driver') != 'external' and job.get('compaction') is False
                and job.get('backend_location') == 'local')


def job_history():
    return {'max_events': 50, 'trim_events': 20}


def job_defaults(config):
    threshold = config.get('context_guard_threshold', .80)
    if type(threshold) not in (int, float) or not 0 < threshold < 1:
        threshold = .80
    return {'context_reset_threshold': threshold,
            'event_history': job_history()}


def job_target(job):
    return '__standalone__' if job.get('standalone') else job['parent']


def job_packet(service, job, definition, wake):
    """Reconstruct this job's selected events, never implicit parent history."""
    from . import spawning
    origin = job.get('origin') or job['id']
    folder = service['root'] / 'ephemera' / origin
    target = job_target(job)
    delivered = set()

    def observations(setting):
        with contextlib.closing(dbs.reader(service['root'])) as db:
            delivered.update(context.delivered_event_ids(db, target, execution=job['id'], origin=origin))
            if job.get('include_history'):
                delivered.update(context.delivered_event_ids(db, target))
                if job.get('parent_job'):
                    delivered.update(context.delivered_event_ids(
                        db, target, execution=job['parent_job'], origin=job['parent_job']))
            return context.history_events(db, setting, delivered, wake['seq'],
                                          disclosure.execution_location(db, job, job['id']),
                                          disclosure.execution_provider(db, job, job['id']))

    projection = context.packet(folder, definition, observations, wake, service['config'].get('global_tree'),
                                delivered_ids=delivered, job_root=service['root'],
                                default_history=job_history() if local_job(job) else None,
                                flag_identity=target if job.get('include_history') else None)
    packet = projection['context']
    if not job.get('standalone'):
        guidance = spawning.job_guidance(job.get('parent_job') or target)
        if guidance not in packet['instructions']:
            packet['instructions'] += guidance
        standing = job.get('options', {}).get('child_instructions')
        if standing:
            packet['instructions'] += '\n\nStanding child instructions:\n' + standing
    if local_job(job):
        brief = job.get('brief') or (job.get('input') or {}).get('text')
        if brief:
            packet['history'].insert(0, {'role': 'user', 'content': brief})
        # Cold wakes after the continuation interval still need the last handoff.
        if job.get('handoff') and wake['type'] != 'context.refreshed':
            packet['history'].insert(1, {'role': 'user', 'content': job['handoff']})
    else:
        packet['preserve_native_history'] = True
    return projection


def job_active(db, job):
    from .service import _active_hereditary_holds
    if not local_job(job):
        return False
    parent = dbs.get(db, 'identities', job['parent'])
    if parent and parent.get('state') in ('deleted', 'stopped'):
        return False
    return (not job.get('successor') and job.get('admission') == 'accepted'
            and job.get('state', 'active') in ('active', 'idle', 'queued', 'running', 'waiting')
            and not job.get('held') and not job.get('inherited_holds')
            and not _active_hereditary_holds(db, job['parent'], job.get('parent_job')))


def _handoff_summary(handoff):
    """Content-free metadata for the durable lifecycle observation."""
    text = handoff if isinstance(handoff, str) else ''
    if not text:
        return 'empty handoff'
    lines = len(text.splitlines())
    return f'{len(text)} chars, {lines} line' + ('' if lines == 1 else 's')


def _refresh_cause(record):
    automated = (record.get('state') == 'draining'
                 or str(record.get('operation') or '').startswith('automatic:'))
    if automated:
        return 'context_pressure'
    return 'manual_refresh' if record.get('handoff') else 'manual_reset'


def _publish_context_refreshed(db, *, identity_id, job, old, new, cause, handoff, at):
    """Record a routine context refresh on the canonical lifecycle stream."""
    from .service import publish_tx
    if dbs.get(db, 'streams', 'agent.lifecycle') is None:
        dbs.put(db, 'streams', 'agent.lifecycle', {'id': 'agent.lifecycle'})
    payload = {
        'identity': identity_id,
        'kind': 'ephemeral' if job else 'persistent',
        'execution': new,
        'previous_execution': old,
        'new_execution': new,
        'cause': cause,
        'handoff_summary': _handoff_summary(handoff),
    }
    if job:
        origin = job.get('origin') or job.get('id') or old
        payload.update(job=origin, origin=origin)
    return publish_tx(db, 'agent.lifecycle', 'context.refreshed', payload,
                      'runtime', 'context-refreshed:' + old, at=at)


def key(subject, owner):
    return subject['id'] if 'instance' in subject else 'execution:' + (subject.get('origin') or owner)


def holds(record, owner):
    """Read-only check for either side of a committed handoff."""
    return bool(record and record['state'] in HELD and
                owner in (record['instance'], record.get('execution')))


def current(db, subject, owner):
    ident = key(subject, owner)
    record = dbs.get(db, 'context_controls', ident)
    # A committed transition stays authoritative only for the execution it names.
    # `advance()` keeps `instance` on the predecessor while `execution` names the
    # successor it is creating, so both must be honoured. A hold left on a
    # retired execution (for example after an exhaustion respawn replaced it
    # outside this authority) must not keep the replacement's deliveries held.
    if record and (record['instance'] == owner or holds(record, owner)):
        return record
    # Import old rollover state once. An already admitted warning must never be
    # reissued just because the controller was upgraded or restarted.
    legacy = dbs.get(db, 'context_resets', ident)
    if legacy and legacy.get('instance') == owner:
        record = {'id': ident, 'instance': owner, 'state': 'draining',
                  'notice_admitted': True, 'used': legacy.get('used_tokens', 0),
                  'limit': legacy.get('context_limit', DEFAULT_WINDOW),
                  'ratio': legacy.get('ratio', 0), 'threshold': legacy.get('ratio', 0),
                  'at': legacy.get('at', time.time())}
        dbs.put(db, 'context_controls', ident, record)
        db.execute("DELETE FROM objects WHERE kind='context_resets' AND id=?", (ident,))
        return record
    return {'id': ident, 'instance': owner, 'state': 'open', 'used': 0}


def native_usage(native):
    return max(native.get('last_total_tokens') or 0, native.get('prompt_tokens') or 0,
               (native.get('last_cache_tokens') or 0) + (native.get('last_prefill_tokens') or 0))


def receipt_usage(latest):
    return latest.get('total_tokens') or ((latest.get('prompt_tokens') or 0) + (latest.get('completion_tokens') or 0))


async def assess(service, subject, owner, threshold, api):
    """Latch pressure until replacement; short auxiliary requests cannot reopen delivery."""
    with dbs.transaction(service['root']) as db:
        record = current(db, subject, owner)
    held = record['state'] in HELD
    if service.get('config', {}).get('context_guard_enabled', True) is False:
        return record if held else None
    try:
        telemetry = await api(service, 'telemetry') or {}
        native = ((telemetry.get('instances') or {}).get(owner) or {})
        used = native_usage(native)
        if not used:
            metrics = await api(service, 'metrics') or {}
            latest = (((metrics.get('instances') or {}).get(owner) or {}).get('tokens') or {}).get('latest') or {}
            used = receipt_usage(latest)
        backends = await api(service, 'backends') or {}
        backend = backends.get(subject.get('backend')) or {}
    except Exception:
        return record if held else None
    limit = backend.get('context') or DEFAULT_WINDOW
    used = max(record['used'], used)
    ratio = used / float(limit)
    near_ceiling = used + 4096 >= limit - (backend.get('output') or 0)
    with dbs.transaction(service['root']) as db:
        record = current(db, subject, owner)
        # Keep observations current under a committed hold: a later diagnostic must not
        # read the pressure at notice time while the real prompt approaches the ceiling.
        used = max(record['used'], used)
        observed = record.get('observed') or {'tokens': int(record.get('used') or 0),
                                              'at': record.get('at') or time.time()}
        # Measured growth resets the stall clock that lets a committed refresh
        # advance when the execution can no longer yield (see advance()).
        if used > int(observed.get('tokens') or 0):
            observed = {'tokens': used, 'at': time.time()}
        record.update(used=used, limit=limit, ratio=ratio, threshold=threshold,
                      near_ceiling=near_ceiling, observed=observed)
        if record['state'] in HELD:
            dbs.put(db, 'context_controls', record['id'], record)
            return record
        if ratio >= threshold or near_ceiling:
            record.update(state='draining', at=time.time())
        dbs.put(db, 'context_controls', record['id'], record)
    return record if record['state'] in HELD else None


async def notify(service, record, api, *, busy=True):
    """One frozen save/refresh notice, shared by delivery admission and rollover."""
    with dbs.transaction(service['root']) as db:
        record = dbs.require(db, 'context_controls', record['id'])
        if record['state'] != 'draining' or record.get('notice_admitted'):
            return None
        if 'notice' not in record:
            pct = int(round(record['ratio'] * 100))
            text = (f'Context usage reached {pct}% ({record["used"]}/{record["limit"]} tokens). '
                    'New events are held until your context refresh completes. '
                    'Finish the current step and save durable facts and the remaining plan to your knowledge tree. '
                    'Then call refresh_context with a handoff containing the next step and relevant tree addresses, '
                    'and end this turn. refresh_context is served by the cointos MCP server; if it is not in '
                    'your direct tool list, call it through Code Mode (tools.cointos.refresh_context) instead '
                    'of searching for another tool. '
                    'The fresh context will receive your handoff and continue automatically.')
            if record.get('near_ceiling'):
                text = 'You’re close to the hard context limit. Do not start another tool call except saving and refresh_context. ' + text
            record['notice'] = {'id': 'ctxrefresh_' + dbs.digest(record['instance'])[:24],
                                'mode': 'inject' if busy else 'queue', 'text': text}
            dbs.put(db, 'context_controls', record['id'], record)
    await api(service, 'instances/' + record['instance'] + '/inputs', record['notice'])
    with dbs.transaction(service['root']) as db:
        latest = dbs.require(db, 'context_controls', record['id'])
        latest['notice_admitted'] = True
        dbs.put(db, 'context_controls', latest['id'], latest)
    return {'action': 'yield_requested' if busy else 'flush_queued',
            'ratio': record['ratio'], 'flush_request': record['notice']['id']}


def request(service, identity_id, owner, handoff, operation=None, *, allow_empty=False):
    if allow_empty:
        if handoff != '':
            raise ValueError('reset_context takes no handoff')
    elif not isinstance(handoff, str) or not handoff.strip():
        raise ValueError('refresh_context requires a nonempty handoff')
    if operation is None or (isinstance(operation, str) and not operation.strip()):
        prefix = 'reset_' if allow_empty else 'refresh_'
        operation = prefix + dbs.digest([owner, handoff])[:16]
    elif not isinstance(operation, str):
        raise ValueError('refresh_context id must be a string when provided')
    with dbs.transaction(service['root']) as db:
        actor = dbs.get(db, 'actors', owner) or {}
        job = dbs.get(db, 'ephemera', owner) if actor.get('ephemeral') else None
        identity = job or dbs.require(db, 'identities', identity_id)
        if job:
            if allow_empty or actor['identity'] != identity_id or not job_active(db, job):
                raise ValueError('only an active local job may refresh itself')
        elif identity['state'] != 'active' or identity['instance'] != owner:
            raise ValueError('only the active identity execution may refresh itself')
        record = current(db, identity, owner)
        if record.get('operation'):
            if record['operation'] != operation or record['handoff'] != handoff:
                raise ValueError('this execution already has a different context refresh')
        else:
            record.update(state='requested', operation=operation, handoff=handoff, at=time.time())
            dbs.put(db, 'context_controls', record['id'], record)
    return {'id': operation, 'accepted': True, 'state': 'refresh_pending'}


async def advance(service, owner, request_id, api, binding, execution):
    """Evaluate pressure or advance its handoff after the current turn settles."""
    from .lifecycle import not_found, retire
    with contextlib.closing(dbs.reader(service['root'])) as db:
        actor = dbs.get(db, 'actors', owner)
        if not actor:
            return None
        job = dbs.get(db, 'ephemera', owner) if actor.get('ephemeral') else None
        if actor.get('ephemeral'):
            if not job_active(db, job):
                return None
            identity = job
            folder = service['root'] / 'ephemera' / (job.get('origin') or owner)
        else:
            identity = dbs.get(db, 'identities', actor['identity'])
            if not identity or identity['state'] != 'active' or identity['instance'] != owner:
                return None
            folder = context.identity_directory(service['root'], identity)
    if job:
        # The pressure loop needs only the policy. Load startup knowledge at handoff.
        config = json.loads((folder / 'agent.json').read_text())
    else:
        config, _ = context.configuration(folder, service['config'].get('global_tree'))
    with dbs.transaction(service['root']) as db:
        record = current(db, identity, owner)
    threshold = config.get('context_reset_threshold')
    if job and threshold is not None:
        context.validate_context_reset_threshold(threshold)
    if job and config.get('compaction') and record['state'] not in HELD:
        return None
    if job and threshold is None and not config.get('compaction', False):
        threshold = job_defaults(service['config'])['context_reset_threshold']
    if record['state'] not in HELD and threshold is None:
        return None
    # Observe pressure under a committed hold too. Freezing `used`, `ratio` and
    # `near_ceiling` at notice time hid the approach to the engine window and
    # left the ceiling branch below unable to fire. assess() keeps a held record
    # held, so this refreshes the observation without reopening delivery.
    if threshold is not None:
        record = await assess(service, identity, owner, threshold, api)
        if record is None:
            return None
    old = record['instance']
    cause = _refresh_cause(record)
    if record['state'] in ('draining', 'requested'):
        status = await api(service, 'instances/' + old + '/status')
        if job and status.get('phase') in ('exhausted', 'complete', 'failed', 'cancelled'):
            return None
        if (status.get('phase') in ('paused', 'stopped', 'deleted')
                or status.get('instance', {}).get('state') in ('paused', 'stopped', 'deleted')):
            return None
        telemetry = await api(service, 'telemetry') or {}
        native = ((telemetry.get('instances') or {}).get(old) or {})
        requests = status.get('requests', [])
        notice = (record.get('notice') or {}).get('id')
        refresh = next((item for item in requests if notice and item.get('id') == notice), None)
        # Any live engine job or any other outstanding request is work that a
        # rollover would interrupt. The refresh notice is excluded: it is only
        # completed when its own turn ends, so waiting for it to settle is not
        # a safety property.
        busy = (bool(native.get('active') or native.get('running'))
                or any(item.get('state') in ('queued', 'running')
                       and (notice is None or item.get('id') != notice)
                       for item in requests))
        if not busy and refresh and refresh.get('state') in ('queued', 'running'):
            # Keep waiting unless that turn has already failed repeatedly while
            # the committed history stopped growing: then the execution cannot
            # yield and the handoff it already has must take over.
            busy = not _cannot_yield(
                record, refresh,
                stall=float((service.get('config') or {}).get(
                    'context_rollover_stall_seconds', ROLLOVER_STALL_SECONDS)))
        if record['state'] == 'draining' and not record.get('notice_admitted'):
            if busy or not record.get('near_ceiling'):
                return await notify(service, record, api, busy=busy)
        if busy:
            return None
        if record['state'] == 'draining':
            # A completed save/yield notice is also a handoff; older agents can
            # finish the transition without waiting for an unrelated event.
            request(service, actor['identity'], old, CONTINUE, 'automatic:' + old)
            with contextlib.closing(dbs.reader(service['root'])) as db:
                record = dbs.require(db, 'context_controls', record['id'])
        if job:
            record = _prepare_job(service, job, actor, config, record, execution, binding)
        else:
            with contextlib.closing(dbs.reader(service['root'])) as db:
                station = dbs.require(db, 'stations', identity['station'])
                loc = disclosure.execution_location(db, identity)
                prov = disclosure.execution_provider(db, identity)
                last_seq = db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
                delivered_ids = context.delivered_event_ids(db, identity['id'])
            new = execution(service, 'context-refresh:' + old)
            compaction = config.get('compaction', identity.get('compaction', True))
            wake = {'id': 'context_refresh_' + dbs.digest(old)[:24],
                    'seq': last_seq + 1,
                    'stream': 'agent.lifecycle', 'type': 'context.refreshed',
                    'publisher': identity['id'], 'at': record['at'],
                    'payload': {'previous': old, 'handoff': record['handoff']}}
            def events(setting):
                with contextlib.closing(dbs.reader(service['root'])) as db:
                    return context.history_events(db, setting, delivered_ids, last_seq, loc, prov)

            projection = context.packet(folder, identity['definition'], events, wake,
                                        service['config'].get('global_tree'),
                                        delivered_ids=delivered_ids, flag_identity=identity['id'], job_root=service['root'])
            payload = {'id': new, 'backend': identity['backend'],
                       'station': binding(service, station, new, context.identity_knowledge(service['root'], identity), lineage=[identity['id']]),
                       'compaction': compaction, 'priority': priorities.identity(service['config'], identity['definition']),
                       'title': identity['definition'].get('name', identity['id'])}
            if 'privacy' in identity['definition']:
                payload['privacy'] = identity['definition']['privacy']
            with dbs.transaction(service['root']) as db:
                record.update(state='creating', execution=new, payload=payload,
                              input={'id': wake['id'], 'mode': 'queue', **projection})
                dbs.put(db, 'context_controls', record['id'], record)
                dbs.put(db, 'actors', new, {'execution': new, 'identity': identity['id'], 'ephemeral': False})
    new = record['execution']
    if record['state'] == 'creating':
        try:
            await api(service, 'instances/' + new + '/status')
        except Exception as error:
            if not not_found(error):
                raise
            try:
                await api(service, 'instances', record['payload'])
            except ValueError as error:
                if not str(error).startswith('HTTP 409'):
                    raise
                await api(service, 'instances/' + new + '/status')
        with dbs.transaction(service['root']) as db:
            if job:
                from . import lifecycle
                if not job_active(db, dbs.require(db, 'ephemera', old)):
                    return None
                successor = dbs.require(db, 'ephemera', new)
                successor.update(admission='accepted', state='idle')
                dbs.put(db, 'ephemera', new, successor)
                lifecycle.bind_job_successor(db, old, new)
                if successor.get('standalone'):
                    inbox = dbs.require(db, 'subscriptions', 'messages.' + old)
                    dbs.put(db, 'subscriptions', 'messages.' + new, {
                        **inbox, 'id': 'messages.' + new, 'equals': {'payload.to': new}})
                else:
                    lifecycle.ensure_job_message_inbox(db, successor)
                predecessor = dbs.require(db, 'ephemera', old)
                predecessor['state'] = 'stopped'
                dbs.put(db, 'ephemera', old, predecessor)
                dbs.put(db, 'previous_transcripts', old, {'execution': old, 'identity': actor['identity'],
                    'path': None, 'native': True, 'kind': 'ephemeral', 'job_origin': successor['origin'],
                    'authorized_execution': new, 'retired_at': time.time(), 'successor': new})
                evaluation = dbs.get(db, 'evaluations', old)
                if evaluation and evaluation.get('outcome') == 'pending':
                    dbs.put(db, 'evaluations', new, {**evaluation, 'id': new})
                    dbs.put(db, 'evaluations', old, {**evaluation, 'outcome': 'superseded', 'successor': new})
            else:
                current_identity = dbs.require(db, 'identities', identity['id'])
                if current_identity['state'] != 'active' or current_identity['instance'] != old:
                    return None
                current_identity.update(instance=new, compaction=record['payload']['compaction'])
                dbs.put(db, 'identities', identity['id'], current_identity)
                dbs.put(db, 'previous_transcripts', old, {'execution': old, 'identity': identity['id'],
                        'path': None, 'native': True, 'kind': 'persistent',
                        'retired_at': time.time(), 'successor': new})
            _publish_context_refreshed(
                db,
                identity_id=actor.get('identity') if job else identity['id'],
                job=job,
                old=old, new=new, cause=cause,
                handoff=record.get('handoff') if isinstance(record.get('handoff'), str) else '',
                at=record.get('at'),
            )
            record['state'] = 'bound'
            dbs.put(db, 'context_controls', record['id'], record)
    await retire(service, old, api)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        if job:
            if not job_active(db, dbs.require(db, 'ephemera', new)):
                return None
        else:
            current_identity = dbs.require(db, 'identities', identity['id'])
            if current_identity['state'] != 'active' or current_identity['instance'] != new:
                return None
    status = await api(service, 'instances/' + new + '/status')
    if (status.get('phase') in ('paused', 'stopped', 'deleted')
            or status.get('instance', {}).get('state') in ('paused', 'stopped', 'deleted')):
        return None
    await api(service, 'instances/' + new + '/inputs', record['input'])
    with dbs.transaction(service['root']) as db:
        record['state'] = 'complete'
        dbs.put(db, 'context_controls', record['id'], record)
    return {'action': 'rolled_over', 'previous': old, 'execution': new}


def _prepare_job(service, job, actor, config, record, execution, binding):
    from .service import job_binding
    old = job['id']
    origin = job.get('origin') or old
    new = execution(service, 'context-refresh:' + old)
    with contextlib.closing(dbs.reader(service['root'])) as db:
        seq = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM events').fetchone()[0]
        station = dbs.require(db, 'stations', job['station'])
    wake = {'id': 'context_refresh_' + dbs.digest(old)[:24], 'seq': seq,
            'stream': 'agent.lifecycle', 'type': 'context.refreshed', 'publisher': origin,
            'at': record['at'], 'payload': {'previous': old, 'handoff': record['handoff']}}
    projection = job_packet(service, job, config, wake)
    initial = {'id': wake['id'], 'mode': 'queue', **projection}
    successor = {**job, 'id': new, 'origin': origin, 'previous': old, 'admission': 'refreshing',
                 'request': wake['id'], 'input': initial, 'created_at': time.time(),
                 'brief': job.get('brief') or job['input']['text'], 'handoff': initial['text'],
                 'state': 'creating'}
    for field in ('history', 'runtime_revision', 'completion_nudge_sent', 'start_waiting', 'revival_request'):
        successor.pop(field, None)
    if job.get('standalone'):
        bound = binding(service, station, new, service['root'] / 'ephemera' / origin / '.knowledge',
                        lineage=[] if job['parent'] == '__standalone__' else [job['parent']])
    else:
        bound = job_binding(service, successor)
    options = job['options']
    payload = {'id': new, 'backend': job['backend'], 'station': bound,
               'lifetime': 'job', 'completion': 'explicit', 'compaction': False,
               'title': ' — '.join(filter(None, (job.get('name'), job.get('title')))) or origin,
               'priority': options['priority'],
               **{k: options[k] for k in ('backend_fallbacks', 'local_agent_exempt') if k in options}}
    record.update(state='creating', execution=new, payload=payload, input=initial)
    with dbs.transaction(service['root']) as db:
        dbs.put(db, 'ephemera', new, successor)
        dbs.put(db, 'actors', new, {**actor, 'execution': new, 'id': new})
        dbs.put(db, 'context_controls', record['id'], record)
    return record
