"""Authenticated controller and model gateway; domain state is plain data."""
import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

from aiohttp import web
from . import background, backend_profiles, admission, context, history, local_agents, model, scheduler, snapshot_manager, store, injection, cache_snapshots

from . import worker_recovery, privacy, lifecycle_push, metrics, inference_control, processes, control_socket, throughput, activity, retention

RETIRE_TIMEOUT_SECONDS = 3.0
WORKER_SLICE = 'cointos-workers.slice'
# An Android Gradle/Kotlin build plus headless emulator peaks at 6.7-7.6 GiB
# anonymous memory; a multi-JVM Gradle/Kotlin test batch in one worker reached
# 10.4 GiB RAM plus 1 GiB swap on 29 December 2026 and livelocked the 10G high
# limit. 14G/16G keeps those working sets resident. Concurrent legitimate
# workers (detector JVM batches, test batches plus Android builds) need two
# full worker allowances, so the aggregate worker slice is bounded at 28G
# high/30G max instead of livelocking at 12G/16G or 22G/24G.
WORKER_MEMORY_HIGH = '14G'
WORKER_MEMORY_MAX = '16G'
WORKER_MEMORY_SWAP_MAX = '1G'


def token(root):
    path = Path(root) / 'token'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text().strip()
    with os.fdopen(fd, 'w') as stream:
        value = secrets.token_urlsafe(32)
        stream.write(value + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    return value


def instance_token(service, ident):
    return hmac.new(service['token'].encode(), ident.encode(), hashlib.sha256).hexdigest()


def process_alive(pid,started):
    return started is not None and processes.alive(pid,started)


def _retry_delay(config, failures):
    base = max(0.01, float(config.get('retry_base_seconds', config.get('poll_seconds', 0.1))))
    cap = max(base, float(config.get('retry_max_seconds', 5.0)))
    return min(cap, base * (2 ** min(max(0, failures - 1), 6)))


def _is_transient_inference_error(error):
    if isinstance(error, (OSError, TimeoutError, asyncio.TimeoutError)):
        return True
    if type(error).__module__.startswith('aiohttp'):
        return True
    message = str(error).lower()
    if 'upstream refused request (http ' in message:
        return any(f'(http {code})' in message for code in ('408', '429', '500', '502', '503', '504'))
    return any(marker in message for marker in (
        'before [done]', 'streaming error', 'has no choices', 'connection', 'timeout', 'temporarily unavailable'
    ))


def _instance_unavailable(service, ident):
    with contextlib.closing(store.reader(service['root'])) as db:
        row = db.execute("SELECT json_extract(body,'$.state'),json_extract(body,'$.exhausted') "
                         "FROM records WHERE kind='instances' AND id=?", (ident,)).fetchone()
    return row is None or row[0] in ('deleted','stopped','paused','exhausted','complete') or bool(row[1])


def _pool_wake(service, name):
    wakes = service.setdefault('pool_wakes', {})
    event = wakes.get(name)
    if event is None:
        event = asyncio.Event()
        wakes[name] = event
    return event


def _notify_pool(service, name):
    wakes = service.get('pool_wakes')
    if wakes and name in wakes:
        wakes[name].set()


def _notify_all_pools(service):
    for event in (service.get('pool_wakes') or {}).values():
        event.set()


def _notify_maintain(service):
    wake = service.get('maintain_wake')
    if wake is not None:
        wake.set()


async def _sleep_paced(service, ident, request, delay):
    deadline = time.monotonic() + delay
    watcher = lifecycle_push.get_watcher(service)
    dirty = watcher.subscribe()
    try:
        dirty.set()
        while not service['closing']:
            if request.transport is None or request.transport.is_closing():
                return False
            if dirty.is_set():
                dirty.clear()
                if _instance_unavailable(service, ident):
                    return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            try:
                await asyncio.wait_for(dirty.wait(), timeout=min(1.0, remaining))
            except asyncio.TimeoutError:
                pass
        return False
    finally:
        watcher.unsubscribe(dirty)


def _replay_chunks(db, ident, record):
    attempt = record.get('attempt')
    chunks = []
    for event in store.events(db, ident):
        if event['kind'] != 'chunk':
            continue
        if attempt is not None and event['data'].get('attempt') not in (None, attempt):
            continue
        chunks.append(event['data']['chunk'])
    return chunks


def worker_launch_command(service, ident):
    """Launch each worker in its own bounded systemd user scope when available."""
    command = [sys.executable, '-m', 'cointos_scheduler.worker', '--root', str(service['root']), '--id', ident]
    # pidfd can report exit before the previous scope has been collected.
    # Give each launch its own scope while keeping the worker's durable ID.
    return bounded_scope(service, f'{ident}-{secrets.token_hex(6)}', command)


def bounded_scope(service, ident, command, *, kind='worker'):
    bus = os.environ.get('DBUS_SESSION_BUS_ADDRESS') or Path(f'/run/user/{os.getuid()}/bus').exists()
    if not (shutil.which('systemd-run') and bus):
        return command
    key = hashlib.sha256(f"{Path(service['root']).resolve()}:{ident}".encode()).hexdigest()[:12]
    safe = ''.join(ch if ch.isalnum() or ch in '_.-' else '_' for ch in ident)
    unit = f'cointos-{kind}-{key}-{safe}'
    return [
        'systemd-run', '--user', '--scope', '--quiet', '--collect',
        f'--unit={unit}', f'--slice={WORKER_SLICE}',
        '-p', f'MemoryHigh={WORKER_MEMORY_HIGH}',
        '-p', f'MemoryMax={WORKER_MEMORY_MAX}',
        '-p', f'MemorySwapMax={WORKER_MEMORY_SWAP_MAX}',
        '--', *command,
    ]


def ensure_worker(service, instance):
    if instance.get('driver')=='external':
        watch_client(service, instance)
        return
    with contextlib.closing(store.reader(service['root'])) as db:
        instance=store.require_instance_metadata(db,instance['id'])
    if instance['state'] in ('stopped', 'deleted', 'exhausted', 'complete') or instance.get('exhausted'):
        return
    if instance.get('local_admission') == 'benched' and _local_backend_location(service, instance) == 'local':
        return
    if instance.get('configuration_error') or backend_error(service, instance) or instance.get('backend_signature') != backend_signature(service['config']['backends'][instance['backend']]):
        return
    recovery = instance.get('worker_recovery') or {}
    if recovery.get('blocked'):
        return
    child = service.setdefault('children', {}).get(instance['id'])
    child_alive = child is not None and child.poll() is None
    if child_alive or process_alive(instance.get('pid'), instance.get('process_started')):
        if recovery and time.time() >= recovery.get('stable_at', float('inf')):
            with store.transaction(service['root']) as db:
                current = store.require(db, 'instances', instance['id'])
                if current.get('worker_recovery') == recovery:
                    worker_recovery.healthy(db, current)
        watch_worker(service,instance['id'],child.pid if child_alive else instance['pid'])
        return
    if time.time() < recovery.get('retry_at', 0):
        return
    if instance.get('inference_blocked'):
        return
    if instance['state'] == 'failed':
        with store.transaction(service['root']) as db:
            current = store.require(db, 'instances', instance['id'])
            if current['state'] == 'failed' and not current.get('exhausted'):
                current['state'] = 'idle'
                store.put(db, 'instances', instance['id'], current)
                store.emit(db, instance['id'], 'daemon.recovering', {'reason': 'automatic-recovery'})
                instance = current
    directory = service['root'] / 'instances' / instance['id']
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = {**os.environ, 'COINTOS_SCHEDULER_URL': service['url'], 'COINTOS_SCHEDULER_INSTANCE_TOKEN': instance_token(service, instance['id'])}
    for backend in service['config']['backends'].values():
        if backend.get('api_key_env'):
            env.pop(backend['api_key_env'], None)
    log_path=directory/'worker.log' if privacy.diagnostics(instance) else Path(os.devnull)
    with log_path.open('ab') as log:
        service['children'][instance['id']] = subprocess.Popen(worker_launch_command(service, instance['id']),
                         env=env, stdout=log, stderr=log, start_new_session=True)
        if recovery:
            with store.transaction(service['root']) as db:
                current = store.require(db, 'instances', instance['id'])
                if current.get('worker_recovery') == recovery:
                    worker_recovery.started(db, current, service['config'])
        watch_worker(service,instance['id'],service['children'][instance['id']].pid)


def normalize_station_providers(station):
    """Normalize provider restriction to allowed_providers and never store local_only."""
    station = dict(station)
    local_only = station.pop('local_only', None)
    if local_only is not None and type(local_only) is not bool:
        raise ValueError('station local_only must be boolean')
    ap = station.get('allowed_providers')
    if ap is not None:
        if not isinstance(ap, list) or any(not isinstance(p, str) or not p.strip() for p in ap):
            raise ValueError('station allowed_providers must be a list of provider names')
        station['allowed_providers'] = list(dict.fromkeys(p.strip() for p in ap))
    elif local_only is True:
        station['allowed_providers'] = ['local']
    return station


def station_backend_error(station, backend_name, backend_info):
    from cointos_router.policy import backend_provider, provider_directory_error
    scope_error = provider_directory_error(backend_provider(backend_name, backend_info), station.get('directory'))
    if scope_error:
        return scope_error
    ap = station.get('allowed_providers')
    if ap is None:
        if station.get('local_only') and backend_info.get('location') != 'local':
            return 'station requires local inference'
        return None
    allowed = set(ap)
    if backend_info.get('location') == 'local':
        return None if 'local' in allowed else 'station provider policy refuses local backend'
    provider = backend_info.get('provider') or (
        backend_name.split('/', 1)[0] if isinstance(backend_name, str) and '/' in backend_name else None
    )
    if provider and provider in allowed:
        return None
    if allowed <= {'local'}:
        return 'station requires local inference'
    return f'station provider policy refuses backend: {backend_name}'


def validate_station(station):
    directory = Path(station.get('directory', '')).expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise ValueError('station directory must exist')
    station = normalize_station_providers(station)
    for field in ('filesystem_roots', 'read_paths', 'knowledge_read', 'knowledge_write'):
        if field not in station:
            continue
        values = station[field]
        if not isinstance(values, list) or any(not isinstance(path, str) or not path.strip() for path in values):
            raise ValueError(f'station {field} must be a list of paths')
        try:
            station[field] = list(dict.fromkeys(str(Path(path).expanduser().resolve(strict=True)) for path in values))
        except (OSError, RuntimeError, ValueError) as error:
            raise ValueError(f'station {field} requires existing paths') from error
    if 'forbidden_roots' in station:
        values = station['forbidden_roots']
        if not isinstance(values, list) or any(not isinstance(path, str) or not path.strip() or '\x00' in path for path in values):
            raise ValueError('station forbidden_roots must be a list of paths')
        try:
            station['forbidden_roots'] = list(dict.fromkeys(str(Path(path).expanduser().resolve()) for path in values))
        except (OSError, RuntimeError, ValueError) as error:
            raise ValueError('station forbidden_roots contains invalid path') from error
    tools = station.get('tools', ['*'])
    if not isinstance(tools, list) or any(not isinstance(item, str) for item in tools):
        raise ValueError('station tools must be a string list')
    mcp = station.get('mcp', {})
    if not isinstance(mcp, dict):
        raise ValueError('station mcp must be an explicit server mapping')
    return {**station, 'directory': str(directory), 'tools': tools, 'mcp': mcp}


def create(service, body):
    ident = body.get('id') or store.identifier('run')
    if not isinstance(ident, str) or not ident or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for char in ident):
        raise ValueError('invalid execution handle')
    backend = body['backend']
    if backend not in service['config']['backends']:
        raise ValueError('unknown backend')
    driver=body.get('driver','opencode')
    if driver not in ('opencode','external'):raise ValueError('driver must be opencode or external')
    if driver=='external' and 'history' in body:raise ValueError('external clients own their conversation history')
    if 'client_pid' in body:
        if driver!='external' or type(body['client_pid']) is not int or body['client_pid']<=0 or not isinstance(body.get('client_started'),str) or not isinstance(body.get('client_boot'),str):
            raise ValueError('client lifetime requires an external process PID, start time and boot ID')
    station = validate_station(body['station'])
    err = station_backend_error(station, backend, service['config']['backends'][backend])
    if err:
        raise ValueError(err)
    compaction = body.get('compaction', True)
    if not isinstance(compaction, bool):
        raise ValueError('compaction must be a boolean')
    if not compaction and service['config']['backends'][backend]['location'] != 'local':
        raise ValueError('compaction cannot be disabled on hosted backends; only local backends may disable compaction')
    fallbacks = body.get('backend_fallbacks', [])
    if not isinstance(fallbacks, list) or any(not isinstance(name, str) for name in fallbacks):
        raise ValueError('backend_fallbacks must be a list of backend IDs')
    for name in fallbacks:
        candidate = service['config']['backends'].get(name)
        if candidate is None or station_backend_error(station, name, candidate):
            raise ValueError('fallback backend is unavailable or exceeds station grants')
        if not compaction and candidate['location'] != 'local':
            raise ValueError('fallback cannot use hosted inference with compaction disabled')
    lifetime = body.get('lifetime', 'persistent')
    if isinstance(lifetime, str) and lifetime.strip().lower() in ('persistent', 'job'):
        lifetime = lifetime.strip().lower()
    if lifetime not in ('persistent', 'job'):
        raise ValueError('lifetime must be persistent or job')
    completion = body.get('completion', 'turn')
    if isinstance(completion, str) and completion.strip().lower() in ('turn', 'explicit'):
        completion = completion.strip().lower()
    if completion not in ('turn', 'explicit'):
        raise ValueError('completion must be turn or explicit')
    if 'privacy' in body:privacy.policy(body['privacy'])
    if 'history' in body:
        history.validate(body['history'])
    if 'weight' in body:
        raise ValueError('weight is no longer supported; use priority')
    scheduler.validate(body.get('priority', 1))
    request = {**body, 'lifetime': lifetime, 'completion': completion, 'station': station, 'id': ident}
    with store.transaction(service['root']) as db:
        old = store.replay(db, 'instances', ident, request)
        if old:
            return old
        info = service['config']['backends'][backend]
        instance = {**request, 'backend_location': info['location'], 'provider': 'local' if info['location']=='local' else info.get('provider', backend.split('/')[0]), 'compaction': compaction, 'backend_signature': backend_signature(info), 'fingerprint': store.digest(request), 'state': 'idle', 'generation': 0,
                    **({'session':'ses_'+secrets.token_hex(16)} if driver=='opencode' else {}), 'created_at': time.time()}
        store.put(db, 'instances', ident, instance)
        store.emit(db, ident, 'instance.created', {'id': ident})
    if _local_backend_location(service, instance) == 'local':
        reconcile_local_agents(service)
    ensure_worker(service, instance)
    return instance


def first_response_fallback(root, ident, config, request_id, error):
    """Retry a fresh job on its router-approved alternatives, before useful work."""
    from cointos_router.policy import backend_provider
    from . import inference_health
    with store.transaction(root) as db:
        instance = store.require(db, 'instances', ident)
        if instance['state'] in ('paused', 'stopped', 'deleted', 'complete') or instance.get('lifetime') != 'job' or instance.get('history') or instance.get('history_imported'):
            return False
        requests = store.instance_requests(db, ident)
        if len(requests) != 1 or requests[0]['id'] != request_id or requests[0]['state'] in ('complete', 'cancelled'):
            return False
        pending = requests[0]
        if pending.get('inference_failure') in ('access_refused', 'model_unavailable', 'invalid_request'):
            error = pending.get('last_error') or error
        reason = inference_health.category(error)
        if reason == 'interrupted':
            # A deliberate cancellation is not a failed first response.
            return False
        old_backend = instance['backend']
        old_provider = backend_provider(old_backend, config['backends'][old_backend])
        remaining = [name for name in instance.get('backend_fallbacks', [])
                     if backend_provider(name, config['backends'].get(name, {})) != old_provider]
        for index, name in enumerate(remaining):
            candidate = config['backends'].get(name)
            if not candidate or station_backend_error(instance['station'], name, candidate):continue
            provider = backend_provider(name, candidate)
            if not instance.get('compaction', True) and candidate['location'] != 'local':continue
            if pending.get('allowed_providers') is not None and provider not in pending['allowed_providers']:continue
            break
        else:return False
        inference_health.failure(db, instance, pending, error)
        instance.update(backend=name, backend_location=candidate['location'], provider=provider,
                        backend_fallbacks=remaining[index+1:], backend_signature=backend_signature(candidate),
                        generation=instance.get('generation', 0)+1, state='idle')
        for key in ('inference_blocked', 'exhausted', 'active_request', 'last_error', 'configuration_error'):
            instance.pop(key, None)
        pending.update(state='interrupted', recovery=True)
        for key in ('retry_at', 'last_error', 'inference_failure', 'completed_at', 'attempts'):
            pending.pop(key, None)
        store.put(db, 'requests', pending['id'], pending)
        store.put(db, 'instances', ident, instance)
        store.emit(db, ident, 'backend.fallback', {'from': old_backend, 'backend': name, 'reason': reason, 'id': request_id})
        return True


def _persist_input(service, instance_id, body):
    with contextlib.closing(store.reader(service['root'])) as db:
        if store.require(db,'instances',instance_id).get('driver')=='external':
            raise ValueError('external clients submit chat/completions directly')
    mode = body.get('mode', 'inject')
    if isinstance(mode, str) and mode.strip().lower() in ('inject', 'queue'):
        mode = mode.strip().lower()
    if mode not in ('inject', 'queue'):
        raise ValueError('mode must be inject or queue')
    ident = body.get('id') or store.identifier('req')
    if not isinstance(ident, str) or not ident:
        raise ValueError('request ID must be a nonempty string')
    if not isinstance(body.get('text'), str) or not body['text'].strip():
        raise ValueError('nonempty text is required')
    if 'context' in body:
        context.validate(body['context'])
    allowed = body.get('allowed_providers')
    if allowed is not None and (not isinstance(allowed, list) or any(not isinstance(p, str) or not p for p in allowed)):
        raise ValueError('allowed_providers must be a list of provider IDs')
    event_priority = body.get('event_priority')
    if event_priority is not None:
        normalized_priority = local_agents.normalize_optional_event_priority(event_priority)
        if normalized_priority is None:
            print(f"cointos_scheduler.service: ignoring unusable event_priority={event_priority!r}; treating as normal", file=sys.stderr)
            event_priority = None
        else:
            event_priority = normalized_priority
    request = {**body, 'instance': instance_id, 'id': ident, 'mode': mode}
    if event_priority is not None:
        request['event_priority'] = event_priority
    elif 'event_priority' in request:
        request.pop('event_priority', None)
    with store.transaction(service['root']) as db:
        instance = store.require(db, 'instances', instance_id)
        old = store.replay(db, 'requests', ident, request)
        if old:
            return old, None
        expected_backend = body.get('expected_backend')
        if expected_backend is not None and instance['backend'] != expected_backend:
            raise ValueError('execution backend changed; retry admission against current status')
        if allowed is not None:
            from cointos_router.policy import backend_provider
            if backend_provider(instance['backend'], service['config']['backends'][instance['backend']]) not in allowed:
                raise ValueError('execution provider is not permitted for this input')
        if instance['state'] in ('deleted', 'stopped', 'exhausted', 'complete') or instance.get('exhausted'):
            raise ValueError('instance is '+('exhausted' if instance.get('exhausted') else instance['state'])+'; create a replacement execution')
        value = {**request, 'fingerprint': store.digest(request), 'state': 'queued', 'created_at': time.time()}
        if _local_backend_location(service, instance) == 'local' and instance.get('local_admission') != 'active':
            # Close the worker race: the queued input is visible in this same
            # transaction, so mark the agent benched until the controller
            # reconciles it into an active seat (or keeps it waiting).
            instance['local_admission'] = 'benched'
            instance.setdefault('local_admission_queued_at', value['created_at'])
            store.put(db, 'instances', instance_id, instance)
        if instance.get('awaiting_event'):
            value['wakes_wait'] = True
            if mode=='queue':value.update(mode='inject',requested_mode=mode)
            if not instance.get('blocking_wait'):
                instance.pop('awaiting_event',None)
                store.put(db,'instances',instance_id,instance)
        store.put(db, 'requests', ident, value)
        store.emit(db, instance_id, 'request.accepted', {'id': ident, 'mode': mode})
    return value, instance


def _finish_input(service, value, instance):
    # Watch registration and worker spawning stay on the controller loop.
    if instance is not None:
        if value['mode'] == 'inject' or value.get('wakes_wait'):
            service['input_notices'].add(instance['id'])
        if _local_backend_location(service, instance) == 'local':
            reconcile_local_agents(service)
        ensure_worker(service, instance)
    return value


def submit_input(service, instance_id, body):
    return _finish_input(service, *_persist_input(service, instance_id, body))


async def submit_input_async(service, instance_id, body):
    # Use the existing control authority's lock rather than racing a stop/rebind
    # while SQLite waits for a worker's writer transaction.
    lock = service.setdefault('control_locks', {}).setdefault(instance_id, asyncio.Lock())
    async with lock:
        value, instance = await asyncio.to_thread(_persist_input, service, instance_id, body)
        return _finish_input(service, value, instance)


# Python callers use the same admission function as HTTP.
submit = submit_input

def configure(service, ident, body):
    if not isinstance(body, dict):
        raise ValueError('configuration body must be a JSON object')
    allowed = ('compaction', 'priority', 'local_agent_exempt')
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        print(f'cointos_scheduler.service: ignoring unknown optional configuration keys {unknown}', file=sys.stderr)
    updates = {}
    if 'compaction' in body:
        if type(body['compaction']) is bool:
            updates['compaction'] = body['compaction']
        else:
            print(f"cointos_scheduler.service: ignoring unusable compaction={body['compaction']!r}; retaining existing value", file=sys.stderr)
    if 'priority' in body:
        try:
            scheduler.validate(body['priority'])
            updates['priority'] = body['priority']
        except ValueError as error:
            print(f"cointos_scheduler.service: ignoring unusable priority={body['priority']!r} ({error}); retaining existing value", file=sys.stderr)
    if 'local_agent_exempt' in body:
        if type(body['local_agent_exempt']) is bool:
            updates['local_agent_exempt'] = body['local_agent_exempt']
        else:
            print(f"cointos_scheduler.service: ignoring unusable local_agent_exempt={body['local_agent_exempt']!r}; retaining existing value", file=sys.stderr)
    with store.transaction(service['root']) as db:
        instance=store.require(db,'instances',ident)
        if instance['state']=='deleted':raise ValueError('instance is deleted')
        if updates.get('compaction') is False and service['config']['backends'][instance['backend']]['location']!='local':
            raise ValueError('only local agents may disable compaction')
        changed={key:value for key,value in updates.items()
                 if instance.get(key,{'compaction':True,'priority':1,'local_agent_exempt':False}[key])!=value}
        if changed:
            instance.update(changed)
            store.put(db,'instances',ident,instance)
            store.emit(db,ident,'instance.configuration',changed)
    if changed and _local_backend_location(service, instance) == 'local':
        reconcile_local_agents(service)
    return instance


def rebind(service, ident, body):
    """Explicit stopped execution reconfiguration; canonical native session stays put."""
    if not {'id','backend'}<=set(body) or set(body)-{'id','backend','station'} or not isinstance(body['id'], str) or not body['id']:
        raise ValueError('backend change requires stable id and backend')
    backend = service['config']['backends'].get(body['backend'])
    if backend is None:raise ValueError('unknown backend')
    with store.transaction(service['root']) as db:
        instance = store.require(db, 'instances', ident)
        request = {'instance': ident, **body}
        old = store.replay(db, 'backend_changes', body['id'], request)
        if old:return instance
        if instance['state'] != 'stopped' or process_alive(instance.get('pid'), instance.get('process_started')):
            raise ValueError('backend change requires a stopped worker')
        if instance.get('exhausted'):raise ValueError('exhausted execution needs replacement')
        station=validate_station(body['station']) if 'station' in body else normalize_station_providers(instance['station'])
        err = station_backend_error(station, body['backend'], backend)
        if err:
            raise ValueError(err)
        if not instance.get('compaction', True) and backend['location'] != 'local':
            raise ValueError('hosted backend requires compaction')
        if body['backend'] != instance['backend'] and any(r['instance']==ident and r['state'] in ('queued','running','interrupted','failed')
               for r in store.instance_requests(db,ident,states=('queued','running','interrupted','failed'))):
            raise ValueError('resolve unfinished requests before changing backend')
        previous = instance['backend']
        instance.update(backend=body['backend'],station=station, backend_signature=backend_signature(backend),generation=instance.get('generation', 0)+1)
        instance.pop('retire_pending', None)
        store.put(db,'instances',ident,instance)
        store.put(db,'backend_changes',body['id'],{**request,'fingerprint':store.digest(request)})
        store.emit(db,ident,'instance.backend',{'previous':previous,'backend':body['backend']})
        service.get('retire_backoff', {}).pop(ident, None)
        return instance


def arm_wait(service, db, instance, after_requests):
    ident=instance['id']
    admitted = False
    if after_requests is not None:
        for item in store.request_metadata(db,ident):
            if item['instance'] != ident or item['id'] in after_requests:continue
            if item['state']=='queued':
                item=store.require(db,'requests',item['id'])
                item['wakes_wait']=True
                if item.get('mode')=='queue':item.update(mode='inject',requested_mode='queue')
                store.put(db,'requests',item['id'],item)
                service['input_notices'].add(ident)
            elif item.get('admitted_at') or item['state'] in ('running','complete'):
                admitted=True
    if admitted:
        instance.pop('awaiting_event',None);instance.pop('blocking_wait',None)
    else:
        instance['awaiting_event'] = True
        if after_requests is not None:
            instance['blocking_wait']=True
            instance['wait_after_requests']=after_requests


def _sync_open_inference_state(db, ident, target_state, from_states):
    """Atomically align open inference records with their owning instance's control state."""
    now = time.time()
    for record in store.open_inference_for_instance(db, ident, states=from_states):
        record['state'] = target_state
        if target_state == 'paused':
            record['paused_at'] = now
        elif target_state == 'running':
            record.pop('paused_at', None)
        elif target_state == 'cancelled':
            record['cancelled_at'] = now
            record.pop('paused_at', None)
        store.put(db, 'inference', record['id'], record)


def _reconcile_stale_inference_states(root):
    """On startup, align any open inference records whose owning instance is paused or terminal."""
    with store.transaction(root) as db:
        for state in ('running', 'paused', 'uncertain'):
            for record in store.inference_by_state(db, state):
                owner = record.get('instance')
                if not owner:
                    continue
                inst = store.get(db, 'instances', owner)
                if inst is None or inst.get('state') in ('stopped', 'deleted', 'complete', 'failed', 'exhausted') or inst.get('exhausted'):
                    record['state'] = 'cancelled'
                    record['cancelled_at'] = time.time()
                    record.pop('paused_at', None)
                    store.put(db, 'inference', record['id'], record)
                elif inst.get('state') == 'paused' and state == 'running':
                    record['state'] = 'paused'
                    record['paused_at'] = time.time()
                    store.put(db, 'inference', record['id'], record)


async def control(service, ident, action, command_id=None, authority=None, sequence=None, result=None, after_requests=None):
    lock=service.setdefault('control_locks',{}).setdefault(ident,asyncio.Lock())
    async with lock:
        return await _control(service,ident,action,command_id,authority,sequence,result,after_requests)


async def _control(service, ident, action, command_id=None, authority=None, sequence=None, result=None, after_requests=None, *, silent=False):
    with store.transaction(service['root']) as db:
        instance = store.require(db, 'instances', ident)
        if (authority is None)!=(sequence is None) or (authority is not None and (not isinstance(authority,str) or not authority or type(sequence) is not int or sequence<1)):
            raise ValueError('control authority requires a positive integer sequence')
        if action in ('wait', 'complete') and (not isinstance(command_id, str) or not command_id):
            raise ValueError('wait/complete requires a stable command id')
        if action == 'complete' and not isinstance(result, str):
            raise ValueError('complete requires result text')
        if after_requests is not None and (action not in ('wait','resume') or not isinstance(after_requests,list)
                or any(not isinstance(item,str) for item in after_requests)):
            raise ValueError('wait/resume after_requests must be a list of input IDs')
        command={'id':command_id,'instance':ident,'action':action,**({'authority':authority,'sequence':sequence} if authority is not None else {})}
        if action == 'complete':command['result'] = result
        if after_requests is not None:command['after_requests'] = after_requests
        receipt=store.get(db,'commands',command_id) if command_id else None
        if receipt and (receipt['instance']!=ident or receipt['action']!=action):
            raise ValueError('control command ID reused with different action')
        if receipt and receipt.get('result') != command.get('result'):
            raise ValueError('control result changed on replay')
        if receipt and receipt.get('after_requests') != command.get('after_requests'):
            raise ValueError('wait input boundary changed on replay')
        if receipt and any(receipt.get(k)!=command.get(k) for k in ('authority','sequence')):raise ValueError('control command order changed on replay')
        if receipt and receipt['state'] in ('applied','superseded'):return instance
        order_key=store.digest([ident,authority])
        latest=store.get(db,'control_versions',order_key) if authority else None
        if latest and (sequence<latest['sequence'] or (sequence==latest['sequence'] and receipt is None)):
            if receipt:
                receipt['state']='superseded';store.put(db,'commands',command_id,receipt);return instance
            raise ValueError('stale control sequence')
        if receipt is None:
            previous_state=instance['state']
            if instance['state'] == 'deleted':
                if action == 'delete':
                    if authority:store.put(db,'control_versions',order_key,{'sequence':sequence})
                    if command_id:store.put(db,'commands',command_id,{**command,'state':'applied'})
                    return instance
                raise ValueError('instance is deleted')
            if instance['state'] == 'complete' and action not in ('complete', 'delete'):
                raise ValueError('instance is complete')
            if action == 'wait':
                if instance['state'] in ('stopped', 'exhausted') or instance.get('exhausted'):
                    raise ValueError('instance cannot wait while terminal')
                arm_wait(service,db,instance,after_requests)
            elif action == 'complete':
                if instance.get('lifetime') != 'job':
                    raise ValueError('explicit completion requires a job')
                if instance['state'] == 'complete' and instance.get('result') != result:
                    raise ValueError('completed result cannot change')
                instance.update(state='complete', result=result)
                instance.setdefault('completed_at', time.time())
                instance.pop('awaiting_event', None)
                instance.pop('blocking_wait', None)
                instance.pop('wait_after_requests', None)
                instance.pop('active_request', None)
                for request in store.instance_requests(db, ident, states=('queued','running','interrupted','failed')):
                    if request['instance'] == ident and request['state'] in ('queued', 'running', 'interrupted', 'failed'):
                        request.update(state='cancelled', cancelled_from=request['state'], cancelled_by_completion=True)
                        store.put(db, 'requests', request['id'], request)
                        store.emit(db, ident, 'request.cancelled', {'id': request['id'], 'reason': 'explicit-completion'})
                _sync_open_inference_state(db, ident, 'cancelled', ('running', 'paused', 'uncertain'))
            elif action == 'pause':
                instance['state'] = 'paused'
                _sync_open_inference_state(db, ident, 'paused', ('running',))
            elif action == 'resume':
                instance.pop('inference_blocked', None)
                instance.pop('worker_recovery', None)
                release_exhaustion_hold=previous_state=='paused' and instance.get('exhausted')
                if not release_exhaustion_hold and (instance['state'] in ('exhausted','complete') or instance.get('exhausted')):
                    raise ValueError('instance is exhausted; respawn a new instance')
                instance['state'] = 'exhausted' if release_exhaustion_hold else 'idle'
                if not release_exhaustion_hold:
                    instance['generation'] += 1
                    instance.pop('retire_pending', None)
                    service.get('retire_backoff', {}).pop(ident, None)
                    _sync_open_inference_state(db, ident, 'running', ('paused',))
                for request in store.instance_requests(db, ident, states=('interrupted','failed','cancelled')):
                    if not release_exhaustion_hold and request['instance'] == ident and (request['state'] in ('interrupted', 'failed') or
                        (request['state']=='cancelled' and request.get('cancelled_by_stop'))):
                        recovery=request['state'] in ('interrupted','failed') or request.get('cancelled_from') in ('running','interrupted','failed')
                        request.update(state='queued',recovery=recovery)
                        request.pop('cancelled_by_stop',None)
                        request.pop('cancelled_from',None)
                        request.pop('retry_at',None)
                        request.pop('attempts',None)
                        request.pop('inference_failure',None)
                        store.put(db, 'requests', request['id'], request)
            elif action in ('stop', 'delete'):
                instance['state'] = 'deleted' if action == 'delete' else 'stopped'
                instance.pop('active_request', None)
                instance.pop('awaiting_event', None)
                instance.pop('blocking_wait', None)
                instance.pop('wait_after_requests', None)
                for request in store.instance_requests(db, ident, states=('queued','running','interrupted','failed')):
                    if request['instance'] == ident and request['state'] in ('queued', 'running', 'interrupted', 'failed'):
                        request['cancelled_from']=request['state']
                        request['cancelled_by_stop']=action=='stop'
                        request['state'] = 'cancelled'
                        store.put(db, 'requests', request['id'], request)
                        if not silent: store.emit(db,ident,'request.cancelled',{'id':request['id'],'reason':action})
                _sync_open_inference_state(db, ident, 'cancelled', ('running', 'paused', 'uncertain'))
            else:
                raise ValueError('unknown instance action')
            if action in ('stop', 'delete', 'complete'):
                # Deliberate teardown is not a crash. Record the retiring worker
                # identities before the signal so a late pidfd death callback
                # (for example stop -> rebind -> resume in quick succession)
                # cannot misclassify the intentional exit as daemon.died after
                # resume has already returned the instance to idle.
                child = (service.get('children') or {}).get(ident)
                stopped = instance.get('stopped_workers')
                if not isinstance(stopped, dict): stopped = {}
                for pid in (instance.get('pid'), getattr(child, 'pid', None)):
                    if isinstance(pid, int):
                        stopped[str(pid)] = instance.get('process_started')
                if stopped:
                    instance['stopped_workers'] = dict(list(stopped.items())[-4:])
            if action == 'resume' and after_requests is not None:
                if instance.get('exhausted'):raise ValueError('exhausted execution cannot resume into a wait')
                arm_wait(service,db,instance,after_requests)
            if (action in ('stop', 'delete', 'complete') and (action != 'complete' or previous_state != 'complete')
                    and _retire_backend_config(service, instance, instance['backend']) is not None):
                instance['retire_pending'] = {'backend': instance['backend'], 'generation': instance.get('generation', 0)}
            store.put(db, 'instances', ident, instance)
            if not silent and (action != 'complete' or previous_state != 'complete'):
                store.emit(db, ident, 'instance.' + action, {'id': ident, **({'result': result} if action == 'complete' else {})})
            if authority:store.put(db,'control_versions',order_key,{'sequence':sequence})
            if command_id:store.put(db,'commands',command_id,{**command,'state':'applying'})
    paused_owners = service.setdefault('paused_owners', set())
    if action in ('pause', 'stop', 'delete', 'complete'):
        paused_owners.add(ident)
        for pool in service.get('pools', {}).values():
            for job in pool.values():
                if job.get('owner') == ident:
                    job['paused'] = True
    elif action == 'resume':
        paused_owners.discard(ident)
        for pool in service.get('pools', {}).values():
            for job in pool.values():
                if job.get('owner') == ident:
                    job['paused'] = False
        for wake in service.get('pool_wakes', {}).values():
            wake.set()
    if 'background' in service:
        service['background'].changed()
    if not silent and action in ('stop', 'delete', 'complete') and instance.get('server_url') and privacy.diagnostics(instance):
        password_file = service['root'] / 'instances' / ident / 'password'
        if password_file.exists():
            try:
                from . import worker
                password = password_file.read_text()
                data = await asyncio.to_thread(worker.native, instance['server_url'], password,
                    'experimental/session/' + instance['session'] + '/export', timeout=3)
                transcript_data = {'format': 'opencode.projected.v1', 'data': data['data']}
                store.atomic_json(service['root'] / 'instances' / ident / 'transcript.json', transcript_data)
                with store.transaction(service['root']) as db:
                    store.put(db, 'transcripts', ident, transcript_data)
            except Exception:
                pass
    if action in ('stop', 'delete', 'complete'):
        # A worker killed by the scheduler never reaches its own finally block, so
        # publish any rotated credential here before the process group dies.
        from . import worker
        await asyncio.to_thread(worker._reconcile_credentials, service['root'], ident)
        child = service['children'].get(ident)
        registered = process_alive(instance.get('pid'), instance.get('process_started'))
        pid = instance.get('pid') if registered else child.pid if child and child.poll() is None else None
        if pid:
            await asyncio.to_thread(processes.stop,pid,process=child,group=True)
    if action in ('stop', 'delete', 'complete') and instance.get('retire_pending'):
        _schedule_retire(service, ident, instance.get('retire_pending'))
    if _local_backend_location(service, instance) == 'local':
        reconcile_local_agents(service)
    if action == 'resume':
        ensure_worker(service, instance)
    if command_id:
        with store.transaction(service['root']) as db:
            store.put(db,'commands',command_id,{**command,'state':'applied'})
    return instance


def _retire_backend_config(service, instance, backend_name):
    backend = service['config']['backends'].get(backend_name)
    if not backend or backend.get('mode') != 'step':
        return None
    # Only the native control_socket adapter guarantees bounded socket/HTTP timeouts;
    # arbitrary adapters cannot be safely cancelled once entered in a worker thread.
    if backend.get('adapter') != 'cointos_scheduler.control_socket':
        return None
    timeout = backend.get('timeout')
    bounded = timeout if type(timeout) in (int, float) and 0 < timeout < RETIRE_TIMEOUT_SECONDS else RETIRE_TIMEOUT_SECONDS
    retire_backend = {**backend, 'timeout': bounded}
    # A terminal one-shot execution cannot resume. A full retirement
    # snapshot can keep the native bridge busy long after the RPC timeout.
    terminal_job = instance.get('lifetime') == 'job' and instance.get('state') in ('complete', 'deleted')
    if (terminal_job and not backend.get('save_terminal_ephemera', True)) or privacy.policy(instance.get('privacy'))['completed_turns'] == 'discard':
        retire_backend['snapshots'] = False
    return retire_backend


async def _release_compaction_resident(service, instance, backend_name, client_id):
    if service['closing']:
        return
    release_backend = _retire_backend_config(service, instance, backend_name)
    if release_backend is None:
        return
    lock = service['backend_locks'].setdefault(pool_name(release_backend, backend_name), asyncio.Lock())
    try:
        async with lock:
            await asyncio.to_thread(control_socket.release, release_backend, client_id)
    except Exception:
        pass


def _owns_retire_pending(instance, pending):
    return (
        instance is not None
        and pending is not None
        and instance.get('retire_pending') == pending
        and instance['state'] in ('stopped', 'deleted', 'complete')
        and instance.get('generation', 0) == pending.get('generation')
        and instance.get('backend') == pending.get('backend')
    )


def _schedule_retire(service, ident, pending=None):
    if service['closing']:
        return
    backoff = service.setdefault('retire_backoff', {})
    entry = backoff.get(ident)
    if entry is not None:
        if pending is not None and entry.get('pending') != pending:
            backoff.pop(ident, None)
        elif time.monotonic() < entry['retry_at']:
            return
    tasks = service.setdefault('retire_tasks', {})
    existing = tasks.get(ident)
    if existing and not existing.done():
        return
    task = asyncio.create_task(_retire_instance(service, ident))
    tasks[ident] = task
    task.add_done_callback(lambda done: tasks.pop(ident, None) if tasks.get(ident) is done else None)


async def _retire_instance(service, ident):
    backoff = service.setdefault('retire_backoff', {})
    while not service['closing']:
        with contextlib.closing(store.reader(service['root'])) as db:
            instance = store.get(db, 'instances', ident)
        pending = instance.get('retire_pending') if instance else None
        if not pending:
            backoff.pop(ident, None)
            return
        retire_backend = (_retire_backend_config(service, instance, pending['backend'])
                          if _owns_retire_pending(instance, pending) else None)
        if retire_backend is None:
            backoff.pop(ident, None)
            with store.transaction(service['root']) as db:
                current = store.get(db, 'instances', ident)
                if current and current.get('retire_pending') == pending:
                    current.pop('retire_pending', None)
                    store.put(db, 'instances', ident, current)
            return
        lock = service['backend_locks'].setdefault(pool_name(retire_backend, pending['backend']), asyncio.Lock())
        error = None
        ran = False
        async with lock:
            if service['closing']:
                return
            with contextlib.closing(store.reader(service['root'])) as db:
                current = store.get(db, 'instances', ident)
            if not _owns_retire_pending(current, pending):
                continue
            retire_backend = _retire_backend_config(service, current, pending['backend'])
            if retire_backend is None:
                continue
            ran = True
            call = asyncio.create_task(asyncio.to_thread(control_socket.retire, retire_backend, ident))
            try:
                await asyncio.shield(call)
            except asyncio.CancelledError:
                # A thread cannot be cancelled: settle it before releasing backend_lock.
                with contextlib.suppress(Exception):
                    await call
                raise
            except Exception as exc:
                error = exc
        if ran:
            if error is None:
                backoff.pop(ident, None)
                cleared = False
                with store.transaction(service['root']) as db:
                    current = store.get(db, 'instances', ident)
                    if current is None:
                        return
                    if _owns_retire_pending(current, pending):
                        current.pop('retire_pending', None)
                        current.pop('cache_error', None)
                        store.put(db, 'instances', ident, current)
                        cleared = True
                if cleared:
                    return
                continue
            still_owned = False
            with store.transaction(service['root']) as db:
                current = store.get(db, 'instances', ident)
                if current is None:
                    backoff.pop(ident, None)
                    return
                if _owns_retire_pending(current, pending):
                    current['cache_error'] = str(error) if privacy.diagnostics(current) else type(error).__name__
                    store.put(db, 'instances', ident, current)
                    still_owned = True
            if not still_owned:
                backoff.pop(ident, None)
                continue
            entry = backoff.get(ident)
            failures = (entry['failures'] if entry and entry.get('pending') == pending else 0) + 1
            delay = _retry_delay(service['config'], failures)
            backoff[ident] = {
                'pending': pending,
                'failures': failures,
                'retry_at': time.monotonic() + delay,
            }
            # Retry when the backoff expires rather than on the next maintenance pass.
            asyncio.get_running_loop().call_later(delay + 0.001, _schedule_retire, service, ident, pending)
            return


def pool_name(backend, name):
    return backend.get('pool') or ('native:' + backend.get('socket', name) if backend['mode'] == 'step' else 'local:' + backend['url'])


def _backend_for_messages(backend, name, messages):
    """Keep visual turns in the same pool while Halogen places image embeddings."""
    if (backend.get('mode') != 'step' or backend.get('location') != 'local'
            or backend.get('model') != 'Qwen3.8-Flash-Next-Halogen'
            or not backend.get('url')):
        return backend
    if not any(isinstance(part, dict) and part.get('type') in ('image_url', 'input_image')
               for message in messages if isinstance(message, dict) and isinstance(message.get('content'), list)
               for part in message['content']):
        return backend
    # Native /control only carries token IDs. The chat frontend owns the
    # matching pixels and pad positions throughout a whole generation.
    url = backend['url'].rstrip('/')
    return {**backend, 'mode': 'request', 'pool': pool_name(backend, name),
            'url': url if url.endswith('/v1') else url + '/v1'}


def _is_local_job(job):
    return job['backend'].get('location') == 'local'


def _control_backend_for_request(backend):
    """Point the frontend's control endpoint at the base URL of a vision request backend."""
    url = backend.get('url')
    if isinstance(url, str):
        base = url.rstrip('/')
        if base.endswith('/v1'):
            return {**backend, 'url': base[:-3]}
    return backend


async def _release_request_stall_resident(service, backend, owner, pool):
    control_backend = _control_backend_for_request(backend)
    if await cache_snapshots.release_idle_resident(service, control_backend, owner, pool):
        return True
    return await cache_snapshots.release_inactive_resident(service, control_backend, set(), owner)


async def _watch_request_stall(service, backend, owner, pool, progress):
    timeout = service['config'].get('local_request_stall_evict_seconds', 20.0)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = 20.0
    if not timeout > 0:
        return
    retry = min(1.0, timeout)
    while True:
        await asyncio.sleep(retry)
        if time.monotonic() - progress[0] < timeout:
            continue
        try:
            await _release_request_stall_resident(service, backend, owner, pool)
        except Exception:
            pass


def _is_prompt_progress_frame(line):
    if not line.startswith(b'data:'):
        return False
    payload = line[5:].strip()
    if payload == b'[DONE]':
        return False
    try:
        message = json.loads(payload)
    except (TypeError, ValueError):
        return False
    return (isinstance(message, dict)
            and isinstance(message.get('prompt_progress'), dict)
            and not message.get('choices'))


async def _forward_request_mode(service, name, job):
    backend, body, emit = job['backend'], job['body'], job['emit']
    if not (backend.get('location') == 'local' and backend.get('mode') == 'request'
            and backend.get('adapter') == 'cointos_scheduler.control_socket'
            and body.get('stream')):
        await model.forward(backend, body, emit)
        return
    progress = [time.monotonic()]

    async def progress_emit(data):
        raw = data if isinstance(data, (bytes, bytearray)) else str(data).encode()
        forwarded = []
        for line in bytes(raw).splitlines(keepends=True):
            stripped = line.strip()
            if stripped and not stripped.startswith(b':'):
                progress[0] = time.monotonic()
                if _is_prompt_progress_frame(stripped):
                    job['observe'](stripped + b'\n')
                    continue
            forwarded.append(line)
        if forwarded:
            await emit(b''.join(forwarded))

    watcher = asyncio.create_task(
        _watch_request_stall(service, backend, job['owner'], name, progress))
    try:
        # Keep vision turns on the frontend, but ask it for prompt-progress frames
        # so a KV-pool retirement wait is distinguishable from a slow cold prefill.
        await model.forward(backend, {**body, 'return_progress': True}, progress_emit)
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


def _base_scheduling_client(job):
    client = job.get('client', job['owner'])
    if job.get('purpose') == 'compaction' and client.endswith(':client:compaction'):
        return client.removesuffix(':client:compaction')
    return client


def _apply_restored_snapshot(job, result):
    if result is not None and result.restored and result.snapshot is not None:
        job['kv_snapshot'] = result.snapshot
        job['snapshot_restored'] = True


def _notify_local_agents(service):
    wake = service.get('local_agents_wake')
    if wake is not None:
        wake.set()


def _native_progress_counts(state):
    """Snapshot native generated/prefill counters; adapters mutate state in place."""
    if not isinstance(state, dict):
        return 0, 0, 0
    generated = state.get('generated')
    if isinstance(generated, list):
        generated_count = len(generated)
    elif type(generated) is int:
        generated_count = generated
    else:
        generated_count = 0
    prefill = state.get('prefill_tokens')
    position = state.get('prefill_position')
    return (max(0, generated_count),
            prefill if type(prefill) is int else 0,
            position if type(position) is int else 0)


def _local_backend_location(service, instance):
    backend = (service.get('config', {}).get('backends') or {}).get(instance.get('backend'))
    if backend is not None:
        return backend.get('location')
    return instance.get('backend_location')


def _local_memory_headroom(service):
    config = service.get('config') or {}
    backends = [b for b in (config.get('backends') or {}).values()
                if b.get('location') == 'local' and b.get('mode') == 'step']
    if not backends:
        return None
    try:
        available = control_socket.available_bytes()
    except (OSError, RuntimeError, ValueError):
        return None
    reserve = max((b.get('reserve_bytes') or 0 for b in backends), default=0)
    weights = 0
    seen = set()
    for backend in backends:
        weights_bytes = backend.get('weights_bytes') or 0
        key = (backend.get('model'), weights_bytes)
        if key in seen:
            continue
        seen.add(key)
        if backend.get('weights_resident') is True or control_socket._WEIGHTS_RESIDENT.get(backend.get('model')) is True:
            continue
        try:
            weights += control_socket.reserved_weight_bytes(backend)
        except (OSError, RuntimeError, ValueError):
            pass
    return available - weights - reserve


def _local_overload(service, now):
    state = service.setdefault('local_agents_overload', {})
    samples = service.setdefault('local_agents_samples', [])
    config = service.get('config') or {}
    window = float(config.get('local_agent_overload_window_seconds', local_agents.DEFAULT_OVERLOAD_WINDOW_SECONDS))
    ratio = float(config.get('local_agent_overload_prefill_ratio', local_agents.DEFAULT_OVERLOAD_PREFILL_RATIO))
    hold = max(0.0, float(config.get('local_agent_overload_hold_seconds', local_agents.DEFAULT_OVERLOAD_HOLD_SECONDS)))
    grind, detail = local_agents.prefill_grind(samples, now=now, window_seconds=window, prefill_ratio=ratio)
    headroom = _local_memory_headroom(service)
    min_headroom = float(config.get('local_agent_min_headroom_bytes', local_agents.DEFAULT_MIN_HEADROOM_BYTES))
    memory_low = headroom is not None and headroom < min_headroom
    raw = grind or memory_low
    until = float(state.get('until') or 0.0)
    if raw:
        if not state.get('started_at'):
            state['started_at'] = now
        state['until'] = max(until, now + hold)
        state['reason'] = 'memory_headroom' if memory_low else 'prefill'
    elif now >= until:
        state['reason'] = None
        state['started_at'] = None
    overloaded = raw or now < until
    duration = (now - float(state['started_at'])) if (overloaded and state.get('started_at')) else 0.0
    # Prune old step samples so idle services do not retain an unbounded list.
    horizon = now - max(window, 1.0) * 2.0
    if samples and samples[0].get('at', 0) < horizon:
        service['local_agents_samples'] = [item for item in samples if item.get('at', 0) >= horizon]
    state['detail'] = {**detail, 'memory_headroom_bytes': headroom, 'duration_seconds': round(duration, 1)}
    return overloaded, (state.get('reason') if overloaded else None), state['detail']


def _first_work_time(instance, requests, now):
    times = []
    for request in requests or ():
        if request.get('state') not in local_agents.PENDING_REQUEST_STATES:
            continue
        value = request.get('created_at')
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            times.append(float(value))
    if times:
        return min(times)
    if instance.get('lifetime') == 'job':
        created = instance.get('created_at')
        if isinstance(created, (int, float)) and not isinstance(created, bool) and math.isfinite(created):
            return float(created)
    return now


def _clear_local_admission(instance):
    changed = False
    for key in local_agents.ADMISSION_FIELDS:
        if key in instance:
            instance.pop(key, None)
            changed = True
    return changed


def reconcile_local_agents(service, *, now=None, read_db=None):
    """Reconcile local agent seats, event tiers and overload throttling.

    The controller is the sole writer of admission fields.  Worker processes
    read ``local_admission`` and never start a pending turn unless it is
    ``active``.
    """
    if service.get('closing') or 'root' not in service:
        return {}
    now = time.time() if now is None else float(now)
    config = service.get('config') or {}
    backends = config.get('backends') or {}
    max_wait_seconds = config.get('max_wait_seconds', scheduler.DEFAULT_MAX_WAIT_SECONDS)
    if (isinstance(max_wait_seconds, bool) or not isinstance(max_wait_seconds, (int, float))
            or not math.isfinite(max_wait_seconds) or max_wait_seconds <= 0):
        raise ValueError('max_wait_seconds must be a positive finite number')
    max_wait_seconds = float(max_wait_seconds)
    served = service.get('local_agent_served')
    if isinstance(served, dict) and served:
        horizon = now - max(max_wait_seconds * 2.0, 1.0)
        for served_id, stamp in list(served.items()):
            if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                    or not math.isfinite(stamp) or stamp < horizon):
                served.pop(served_id, None)
    local_pool_owners = set()
    for pool in (service.get('pools') or {}).values():
        for job in list(pool.values()):
            future = job.get('future')
            if future is not None and not future.done() and _is_local_job(job):
                owner = job.get('owner')
                if owner:
                    local_pool_owners.add(owner)
    db_ctx = contextlib.nullcontext(read_db) if read_db is not None else contextlib.closing(store.reader(service['root']))
    with db_ctx as db:
        existing = {}
        for instance in store.local_admission_instances(db):
            ident = instance.get('id')
            if not isinstance(ident, str) or not ident:
                continue
            location = _local_backend_location(service, instance)
            if location == 'local' or instance.get('local_admission') is not None or instance.get('local_event_priority') is not None:
                existing[ident] = instance
        engaged = {}
        candidates = {ident: instance for ident, instance in existing.items()
                      if _local_backend_location(service, instance) == 'local'
                      and instance.get('state') not in local_agents.TERMINAL_INSTANCE_STATES
                      and not instance.get('exhausted')}
        pending = store.pending_for_instances(db, candidates)
        for ident, instance in candidates.items():
            requests = pending.get(ident, [])
            has_terminal = None
            if (not requests and ident not in local_pool_owners
                    and not instance.get('active_request')
                    and instance.get('lifetime') == 'job' and instance.get('state') == 'idle'):
                has_terminal = store.has_terminal_requests(db, ident)
            if not local_agents.pending_work(instance, requests, pool_owners=local_pool_owners, now=now, has_terminal=has_terminal):
                continue
            tier = local_agents.highest_event_priority(requests)
            previous = instance.get('local_admission')
            active_since = instance.get('local_admission_active_at')
            queued_at = instance.get('local_admission_queued_at')
            protected_until = None
            if previous == 'active':
                active = True
                active_since = float(active_since) if isinstance(active_since, (int, float)) and not isinstance(active_since, bool) else now
                waiting_since = None
                stored_until = instance.get('local_admission_protected_until')
                if (isinstance(stored_until, (int, float)) and not isinstance(stored_until, bool)
                        and math.isfinite(stored_until) and stored_until > now):
                    protected_until = float(stored_until)
                if protected_until is not None and isinstance(served, dict):
                    served_at = served.get(ident)
                    if (isinstance(served_at, (int, float)) and not isinstance(served_at, bool)
                            and math.isfinite(served_at) and served_at >= active_since):
                        protected_until = None
            elif previous == 'benched':
                active = False
                waiting_since = float(queued_at) if isinstance(queued_at, (int, float)) and not isinstance(queued_at, bool) else _first_work_time(instance, requests, now)
                active_since = None
            else:
                active = False
                waiting_since = _first_work_time(instance, requests, now)
                active_since = None
            engaged[ident] = {
                'id': ident,
                'instance': instance,
                'tier': tier,
                'tier_rank': local_agents.EVENT_RANK[tier],
                'base_priority': _base_scheduling_priority(service, instance),
                'exempt': bool(instance.get('local_agent_exempt')),
                'prev_state': previous,
                'active': active,
                'active_since': active_since,
                'waiting_since': waiting_since,
                'protected_until': protected_until,
            }
    overloaded, overload_reason, overload_detail = _local_overload(service, now)
    general_cap = max(1, int(config.get('max_local_agents', local_agents.DEFAULT_GENERAL_CAP)))
    if overloaded:
        # Critical general-pool seats are never benched, but they still occupy
        # the tightened overload cap rather than adding extra seats on top of
        # it — running 2+ huge local contexts concurrently overflows Halogen's
        # 50% kept-state KV cap and causes infinite cache-eviction prefill hell.
        critical_seats = sum(
            1 for record in engaged.values()
            if not record['exempt']
            and record['tier_rank'] >= local_agents.EVENT_RANK['critical']
        )
        overload_cap = max(1, int(config.get('local_agent_overload_cap', local_agents.DEFAULT_OVERLOAD_CAP)))
        general_cap = max(critical_seats, min(general_cap, overload_cap))
    exempt_cap = max(1, int(config.get('max_local_exempt_agents', local_agents.DEFAULT_EXEMPT_CAP)))
    if overloaded:
        exempt_cap = max(1, min(exempt_cap, overload_cap))
    pools = {
        'general': {'cap': general_cap, 'active': [], 'waiting': []},
        'exempt': {'cap': exempt_cap, 'active': [], 'waiting': []},
    }
    for record in engaged.values():
        pool = pools['exempt' if record['exempt'] else 'general']
        (pool['active'] if record['active'] else pool['waiting']).append(record)
    aging_seconds = float(config.get('local_agent_aging_seconds', local_agents.DEFAULT_AGING_SECONDS))
    preempt_ratio = float(config.get('local_agent_preempt_ratio', local_agents.DEFAULT_PREEMPT_RATIO))
    min_active_seconds = max(0.0, float(config.get('local_agent_min_active_seconds', local_agents.DEFAULT_MIN_ACTIVE_SECONDS)))
    protection_until = now + max_wait_seconds

    def bench_record(record):
        record['active'] = False
        record['active_since'] = None
        record['waiting_since'] = now
        record['protected_until'] = None

    def admit_record(record, *, overdue):
        record['active'] = True
        record['waiting_since'] = None
        record['active_since'] = now
        record['protected_until'] = protection_until if overdue else None

    # Bench excess non-critical active seats (config reduction or overload backstop).
    for pool in pools.values():
        while len(pool['active']) > pool['cap']:
            victims = [record for record in pool['active'] if record['tier_rank'] < local_agents.EVENT_RANK['critical']]
            if not victims:
                break  # critical work keeps its floor; new critical work waits by priority/age
            unprotected = [record for record in victims if record.get('protected_until') is None]
            victim = min(unprotected or victims, key=local_agents.victim_order)
            pool['active'].remove(victim)
            bench_record(victim)
            pool['waiting'].append(victim)
    # Fill free seats by overdue wait first, then event tier/aged priority/wait order.
    for pool in pools.values():
        while len(pool['active']) < pool['cap'] and pool['waiting']:
            overdue = [record for record in pool['waiting']
                       if local_agents.wait_overdue(record, now, max_wait_seconds)]
            if overdue:
                candidate = min(overdue, key=local_agents.overdue_order)
                was_overdue = True
            else:
                candidate = min(pool['waiting'], key=lambda record: local_agents.queue_order(record, now, aging_seconds))
                was_overdue = False
            pool['waiting'].remove(candidate)
            admit_record(candidate, overdue=was_overdue)
            pool['active'].append(candidate)
    # Bounded-wait rotation and priority/tier preemption at the admission boundary.
    progress = True
    while progress:
        progress = False
        for pool in pools.values():
            if not pool['waiting'] or not pool['active']:
                continue
            Active = [record for record in pool['active'] if record.get('protected_until') is None]
            if not Active:
                continue
            overdue = [record for record in pool['waiting']
                       if local_agents.wait_overdue(record, now, max_wait_seconds)]
            chosen = None
            if overdue:
                candidate = min(overdue, key=local_agents.overdue_order)
                victim = min(Active, key=local_agents.victim_order)
                chosen = (candidate, victim, True)
            else:
                Waiting = sorted(pool['waiting'], key=lambda record: local_agents.queue_order(record, now, aging_seconds))
                Active = sorted(Active, key=local_agents.victim_order)
                for candidate in Waiting:
                    for victim in Active:
                        if local_agents.can_preempt(candidate, victim, now=now,
                                                    preempt_ratio=preempt_ratio,
                                                    min_active_seconds=min_active_seconds):
                            chosen = (candidate, victim, False)
                            break
                    if chosen is not None:
                        break
            if chosen is None:
                continue
            candidate, victim, was_overdue = chosen
            pool['waiting'].remove(candidate)
            pool['active'].remove(victim)
            bench_record(victim)
            pool['waiting'].append(victim)
            admit_record(candidate, overdue=was_overdue)
            pool['active'].append(candidate)
            progress = True
            break
    desired = {}
    for ident, record in engaged.items():
        if record['active']:
            fields = {
                'local_admission': 'active',
                'local_admission_active_at': record['active_since'] or now,
                'local_event_priority': record['tier'],
            }
            if record.get('protected_until') is not None:
                fields['local_admission_protected_until'] = record['protected_until']
        else:
            fields = {
                'local_admission': 'benched',
                'local_admission_queued_at': record['waiting_since'] or now,
                'local_event_priority': record['tier'],
            }
        desired[ident] = fields
    changed_pools = False
    became_active = []
    fresh_records = {}
    dirty_ids = []
    for ident in set(existing) | set(desired):
        prev_inst = existing.get(ident)
        fields = desired.get(ident)
        if prev_inst is None:
            if fields is not None:
                dirty_ids.append(ident)
            continue
        if fields is None:
            if any(key in prev_inst for key in local_agents.ADMISSION_FIELDS):
                dirty_ids.append(ident)
        elif not all(prev_inst.get(key) == fields.get(key) for key in local_agents.ADMISSION_FIELDS):
            dirty_ids.append(ident)
    if dirty_ids:
        with store.transaction(service['root']) as db:
            for ident in dirty_ids:
                current = store.get(db, 'instances', ident)
                if current is None:
                    continue
                location = _local_backend_location(service, current)
                fields = desired.get(ident)
                terminal = (location != 'local'
                            or current.get('state') in local_agents.TERMINAL_INSTANCE_STATES
                            or bool(current.get('exhausted')))
                if terminal:
                    fields = None
                previous = current.get('local_admission')
                previous_tier = current.get('local_event_priority')
                if fields is None:
                    if previous is None and previous_tier is None and not any(key in current for key in local_agents.ADMISSION_FIELDS):
                        continue
                    _clear_local_admission(current)
                    store.put(db, 'instances', ident, current)
                    fresh_records[ident] = current
                    changed_pools = True
                    if previous in ('active', 'benched'):
                        store.emit(db, ident, 'local_agent.admission', {
                            'state': 'released', 'previous': previous,
                        })
                    continue
                if all(current.get(key) == fields.get(key) for key in local_agents.ADMISSION_FIELDS):
                    continue
                for key in local_agents.ADMISSION_FIELDS:
                    if key in fields:
                        current[key] = fields[key]
                    else:
                        current.pop(key, None)
                store.put(db, 'instances', ident, current)
                fresh_records[ident] = current
                changed_pools = True
                if previous != current.get('local_admission'):
                    store.emit(db, ident, 'local_agent.admission', {
                        'state': current.get('local_admission'),
                        'previous': previous,
                        'event_priority': current.get('local_event_priority'),
                        'pool': 'exempt' if current.get('local_agent_exempt') else 'general',
                    })
                    if current.get('local_admission') == 'active':
                        became_active.append(ident)
    active_ids = sorted(record['id'] for record in engaged.values() if record['active'])
    benched_ids = sorted(record['id'] for record in engaged.values() if not record['active'])
    active_exempt = sum(1 for record in engaged.values() if record['active'] and record['exempt'])
    next_dwell_at = None
    next_overdue_at = None
    next_protected_at = None
    if benched_ids and min_active_seconds > 0:
        dwell_deadlines = [
            float(record['active_since']) + min_active_seconds
            for record in engaged.values()
            if record['active'] and isinstance(record.get('active_since'), (int, float))
            and float(record['active_since']) + min_active_seconds > now
        ]
        if dwell_deadlines:
            next_dwell_at = min(dwell_deadlines)
    overdue_deadlines = [
        float(record['waiting_since']) + max_wait_seconds
        for record in engaged.values()
        if not record['active'] and isinstance(record.get('waiting_since'), (int, float))
    ]
    if overdue_deadlines:
        next_overdue_at = min(overdue_deadlines)
    protected_deadlines = [
        float(record['protected_until'])
        for record in engaged.values()
        if record.get('protected_until') is not None
    ]
    if protected_deadlines:
        next_protected_at = min(protected_deadlines)
    service['local_agents_status'] = {
        'general_cap': general_cap,
        'exempt_cap': exempt_cap,
        'configured_general_cap': int(config.get('max_local_agents', local_agents.DEFAULT_GENERAL_CAP)),
        'configured_exempt_cap': int(config.get('max_local_exempt_agents', local_agents.DEFAULT_EXEMPT_CAP)),
        'active': len(active_ids),
        'benched': len(benched_ids),
        'active_exempt': active_exempt,
        'active_ids': active_ids,
        'benched_ids': benched_ids,
        'overloaded': bool(overloaded),
        'overload_reason': overload_reason,
        'overload': overload_detail,
        'next_dwell_at': next_dwell_at,
        'next_overdue_at': next_overdue_at,
        'next_protected_at': next_protected_at,
        'sampled_at': now,
    }
    for ident in became_active:
        record = fresh_records.get(ident)
        if record is not None:
            ensure_worker(service, record)
    # Release Halogen KV cache handles for benched local agents so they do not
    # pin half the KV pool and force active agents into cache-eviction prefill hell.
    released_benched = service.setdefault('_benched_released', set())
    for ident in active_ids:
        released_benched.discard(ident)
    for ident in benched_ids:
        if ident in released_benched:
            continue
        rec = engaged.get(ident)
        inst = rec['instance'] if rec else None
        backend_name = inst.get('backend') if inst else None
        if backend_name:
            released_benched.add(ident)
            _schedule_release_benched_owner(service, ident, backend_name)
    if changed_pools or became_active or active_exempt != service.get('_local_active_exempt_previous'):
        service['_local_active_exempt_previous'] = active_exempt
        _notify_all_pools(service)
    return service['local_agents_status']


def _admission_pool(service, name):
    pools = service.setdefault('admission_pools', {})
    pool = pools.get(name)
    exempt_active = int((service.get('local_agents_status') or {}).get('active_exempt', 0))
    limit = int(service['config'].get('max_concurrent_local', 4)) + exempt_active
    max_wait_seconds = service['config'].get('max_wait_seconds', scheduler.DEFAULT_MAX_WAIT_SECONDS)
    if pool is None:
        pool = admission.LocalAdmissionPool(
            max_concurrent=limit,
            snapshot_manager=service.get('snapshot_manager'),
            max_wait_seconds=max_wait_seconds,
        )
        pools[name] = pool
    else:
        if pool.max_wait_seconds != float(max_wait_seconds):
            pool.set_max_wait_seconds(max_wait_seconds)
        if pool.max_concurrent != limit:
            promoted = pool.set_max_concurrent(limit)
            queue = service.get('pools', {}).get(name, {})
            for item in promoted:
                promoted_job = queue.get(item.request_id)
                if promoted_job is not None:
                    _apply_restored_snapshot(promoted_job, item)
    return pool


def _dequeue_job(service, pool, ident):
    queue = service['pools'].get(pool, {})
    if queue.pop(ident, None) is not None and not queue:
        _notify_maintain(service)  # Retry idle captures deferred for this pool.
    if 'background' in service:
        service['background'].wake.set()
    admission_pool = service.get('admission_pools', {}).get(pool)
    if admission_pool is not None:
        promoted = admission_pool.release(ident)
        if promoted is not None:
            promoted_job = queue.get(promoted.request_id)
            if promoted_job is not None:
                _apply_restored_snapshot(promoted_job, promoted)
    _notify_local_agents(service)


def _record_slow_prefill_step(service, now, prefill_seconds, decode_seconds):
    """Update the slow 10-min 90%-response EMA and emit a latched prefill-hell alert."""
    config = service.get('config') or {}
    state = service.setdefault('slow_prefill_ema', {})
    newly_triggered, snapshot = local_agents.update_slow_prefill_ema(
        state,
        now=now,
        prefill_seconds=prefill_seconds,
        decode_seconds=decode_seconds,
        tau_seconds=float(config.get('slow_prefill_tau_seconds', local_agents.DEFAULT_SLOW_PREFILL_TAU_SECONDS)),
        min_work_seconds=float(config.get('slow_prefill_min_work_seconds', local_agents.DEFAULT_SLOW_PREFILL_MIN_WORK_SECONDS)),
        trigger_ratio=float(config.get('slow_prefill_trigger_ratio', local_agents.DEFAULT_SLOW_PREFILL_TRIGGER_RATIO)),
    )
    if newly_triggered and 'root' in service:
        adm = service.get('local_agents_status') or {}
        active_ids = adm.get('active_ids') or []
        benched_ids = adm.get('benched_ids') or []
        try:
            with store.transaction(service['root']) as db:
                store.emit(db, active_ids[0] if active_ids else 'scheduler', 'local_agent.prefill_hell', {
                    'reason': 'slow_prefill_ema',
                    'active_ids': active_ids,
                    'benched_ids': benched_ids,
                    'general_cap': adm.get('general_cap'),
                    'exempt_cap': adm.get('exempt_cap'),
                    'detail': snapshot,
                })
        except Exception:
            pass
    return newly_triggered, snapshot


def _schedule_release_benched_owner(service, owner, backend_name):
    if service.get('closing'):
        return
    backends = (service.get('config') or {}).get('backends') or {}
    backend = backends.get(backend_name)
    if not isinstance(backend, dict):
        return
    if backend.get('mode') != 'step' or backend.get('adapter') != 'cointos_scheduler.control_socket':
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _release():
        timeout = backend.get('timeout')
        bounded = timeout if type(timeout) in (int, float) and 0 < timeout < RETIRE_TIMEOUT_SECONDS else RETIRE_TIMEOUT_SECONDS
        release_backend = {**backend, 'timeout': bounded}
        lock = service['backend_locks'].setdefault(backend_name, asyncio.Lock())
        try:
            async with lock:
                await asyncio.to_thread(control_socket.release, release_backend, owner)
        except Exception:
            pass

    task = loop.create_task(_release())
    tasks = service.setdefault('background_tasks', set())
    tasks.add(task)
    task.add_done_callback(lambda t: tasks.discard(t))


async def _release_evicted_resident(service, pool, job):
    if service['closing'] or job.get('native') is None:
        return
    backend = job['backend']
    if backend.get('mode') != 'step' or backend.get('adapter') != 'cointos_scheduler.control_socket':
        return
    timeout = backend.get('timeout')
    bounded = timeout if type(timeout) in (int, float) and 0 < timeout < RETIRE_TIMEOUT_SECONDS else RETIRE_TIMEOUT_SECONDS
    release_backend = {**backend, 'timeout': bounded}
    client_id = job.get('client', job['owner'])
    lock = service['backend_locks'].setdefault(pool, asyncio.Lock())
    try:
        async with lock:
            await asyncio.to_thread(control_socket.release, release_backend, client_id)
    except Exception:
        pass


async def _settle_admission_result(service, pool, admission_pool, live_by_id, result, holder):
    """Apply a promotion/snapshot and release/requeue every evicted job."""
    promoted_job = live_by_id.get(result.request_id)
    if promoted_job is not None:
        _apply_restored_snapshot(promoted_job, result)
    pending = list(result.evicted)
    while pending:
        victim_id = pending.pop(0)
        if holder == victim_id:
            holder = None
        victim = live_by_id.get(victim_id)
        if victim is None:
            continue
        await _release_evicted_resident(service, pool, victim)
        if not victim['future'].done() and not victim.get('paused') and not victim.get('benched'):
            victim_snapshot = victim.get('kv_snapshot') if victim['backend'].get('snapshots') else None
            requeued = admission_pool.acquire(
                victim['id'],
                priority=victim.get('priority', 1),
                snapshot=victim_snapshot,
            )
            _apply_restored_snapshot(victim, requeued)
            pending.extend(requeued.evicted)
    return holder


def _record_local_agent_served(service, job):
    if not _is_local_job(job):
        return
    owner = job.get('owner')
    if not isinstance(owner, str) or not owner:
        return
    served = service.setdefault('local_agent_served', {})
    served[owner] = time.time()
    if len(served) > 4096:
        cutoff = time.time() - 300.0
        for key, stamp in list(served.items()):
            if not isinstance(stamp, (int, float)) or stamp < cutoff:
                served.pop(key, None)


async def _wait_pool_signal(wake, dirty, timeout=None):
    """Wait until either the pool's in-memory wake or a SQLite commit fires, or timeout elapses."""
    if wake.is_set() or (dirty is not None and dirty.is_set()):
        return
    tasks = [asyncio.create_task(wake.wait())]
    if dirty is not None:
        tasks.append(asyncio.create_task(dirty.wait()))
    try:
        done, pending = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _dispatch_instances(db, owners, previous):
    """One pool-local read snapshot per commit or change of owners."""
    version = db.execute('PRAGMA data_version').fetchone()[0]
    if previous and previous[0] == version and previous[1].keys() == owners:
        return previous
    instances = dict.fromkeys(owners)
    keys = list(owners)
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        marks = ','.join('?' for _ in batch)
        for key, raw in db.execute(f"SELECT id,body FROM records WHERE kind='instances' AND id IN ({marks})", batch):
            instances[key] = json.loads(raw)
    return version, instances


async def dispatch_pool(service, name):
    holder, since = None, 0
    wait_since = {}
    queue = service['pools'][name]
    wake = _pool_wake(service, name)
    watcher = lifecycle_push.get_watcher(service)
    dirty = watcher.subscribe()
    reader = snapshot = None
    try:
      while not service['closing']:
        wake.clear()
        dirty.clear()
        for stale_id in [key for key, item in list(queue.items()) if item['future'].done()]:
            _dequeue_job(service, name, stale_id)
            if holder == stale_id:
                holder = None
        admission_pool = service.get('admission_pools', {}).get(name)
        live_items = [item for item in list(queue.values()) if not item['future'].done()]
        if admission_pool is not None:
            live_ids = {item['id'] for item in live_items}
            for tracked_id in reversed(admission_pool.tracked_ids()):
                if tracked_id not in live_ids:
                    promoted = admission_pool.release(tracked_id)
                    if promoted is not None:
                        promoted_job = queue.get(promoted.request_id)
                        if promoted_job is not None:
                            _apply_restored_snapshot(promoted_job, promoted)
                    if holder == tracked_id:
                        holder = None
        if not live_items:
            # Zero polling when the pool is idle: wait until a job is enqueued or service closes.
            snapshot = None
            await wake.wait()
            continue
        try:
            if reader is None:
                reader = store.reader(service['root'])
            snapshot = _dispatch_instances(reader, {item['owner'] for item in live_items}, snapshot)
            for item in list(live_items):
                instance = snapshot[1][item['owner']]
                if instance is None or instance['state'] in ('stopped', 'deleted', 'exhausted', 'complete') or instance.get('exhausted'):
                    if not item['future'].done():
                        item['future'].set_exception(web.HTTPForbidden(text='instance is unavailable'))
                    _dequeue_job(service, name, item['id'])
                    live_items.remove(item)
                    if holder == item['id']:
                        holder = None
                    continue
                item['paused'] = instance['state'] == 'paused'
                item['benched'] = bool(
                    _is_local_job(item) and instance.get('local_admission') != 'active'
                )
                tier = scheduling_tier(service, instance)
                item['priority'] = tier['priority']
                # Boost only until the first decode token exists. A fresh
                # job (native None) still needs its whole prompt prefilled.
                item['initial_prefill'] = bool(
                    item['backend'].get('mode') == 'step' and item['backend'].get('location') == 'local'
                    and not (item.get('native') or {}).get('generated'))
        except Exception as error:
            service['last_pool_error'] = str(error)
            await _wait_pool_signal(wake, dirty, timeout=service['config']['poll_seconds'])
            continue
        if any(_is_local_job(item) for item in live_items) or name in service.get('admission_pools', {}):
            admission_pool = _admission_pool(service, name)
            live_by_id = {item['id']: item for item in live_items}
            for tracked_id in reversed(admission_pool.tracked_ids()):
                tracked_job = live_by_id.get(tracked_id)
                if tracked_job is None:
                    promoted = admission_pool.release(tracked_id)
                    if promoted is not None:
                        promoted_job = live_by_id.get(promoted.request_id)
                        if promoted_job is not None:
                            _apply_restored_snapshot(promoted_job, promoted)
                    if holder == tracked_id:
                        holder = None
                elif tracked_job.get('benched'):
                    # Keep the paused native state warm; do not spill to disk.
                    admission_pool.suspend(tracked_id)
                    if holder == tracked_id:
                        holder = None
                elif tracked_job.get('paused'):
                    promoted = admission_pool.release(tracked_id)
                    if promoted is not None:
                        # Free the paused turn's KV pins only for a replacement
                        # that now needs the room. An unclaimed pause keeps its
                        # warm resident, so resuming does not cold-prefill.
                        await _release_evicted_resident(service, name, tracked_job)
                        promoted_job = live_by_id.get(promoted.request_id)
                        if promoted_job is not None:
                            _apply_restored_snapshot(promoted_job, promoted)
                    if holder == tracked_id:
                        holder = None
            for tracked_id in admission_pool.tracked_ids():
                tracked_job = live_by_id.get(tracked_id)
                if tracked_job is not None:
                    admission_pool.update_tier(
                        tracked_id,
                        priority=tracked_job.get('priority', 1),
                    )
            claimed_clients = {
                _base_scheduling_client(live_by_id[tracked_id])
                for tracked_id in admission_pool.tracked_ids()
                if tracked_id in live_by_id
            }
            pending_local = [
                item for item in live_items
                if _is_local_job(item) and not item.get('paused') and not item.get('benched')
                and not admission_pool.contains(item['id'])
            ]
            pending_local.sort(key=lambda item: (
                0 if item.get('native') is not None else 1,
                0 if item.get('purpose') != 'compaction' else 1,
                -float(item.get('priority', 1)),
            ))
            for item in pending_local:
                base = _base_scheduling_client(item)
                if base in claimed_clients:
                    continue
                snapshot = item.get('kv_snapshot') if item['backend'].get('snapshots') else None
                result = admission_pool.acquire(
                    item['id'],
                    priority=item.get('priority', 1),
                    snapshot=snapshot,
                )
                claimed_clients.add(base)
                holder = await _settle_admission_result(
                    service, name, admission_pool, live_by_id, result, holder)
            for result in admission_pool.rebalance():
                holder = await _settle_admission_result(
                    service, name, admission_pool, live_by_id, result, holder)
        now = time.monotonic()
        candidates = [
            item for item in live_items
            if now >= item.get('retry_at', 0)
            and not item.get('benched')
            and (not _is_local_job(item) or (admission_pool is not None and admission_pool.is_active(item['id'])))
        ]
        # Bound every local waiter, including agents waiting for a seat or an
        # admission slot: their accrued wait survives benching/suspension.
        # Paused and retry-delayed jobs do not accrue wait.
        ready_ids = {
            item['id'] for item in live_items
            if not item.get('paused') and now >= item.get('retry_at', 0)
        }
        for stale_id in list(wait_since):
            if stale_id not in ready_ids:
                wait_since.pop(stale_id, None)
        for waiting_id in ready_ids:
            wait_since.setdefault(waiting_id, now)
        if not candidates:
            next_retry = min((item.get('retry_at', 0) for item in live_items if item.get('retry_at', 0) > now), default=None)
            wait_timeout = max(0.005, next_retry - now) if next_retry is not None else None
            await _wait_pool_signal(wake, dirty, timeout=wait_timeout)
            continue
        selected = scheduler.pick(
            candidates, now, service['config']['slice_seconds'], holder, since,
            wait_since=wait_since,
            max_wait_seconds=service['config'].get('max_wait_seconds', scheduler.DEFAULT_MAX_WAIT_SECONDS),
        )
        if selected is None:
            await _wait_pool_signal(wake, dirty, timeout=None)
            continue
        wait_since[selected] = now
        if selected != holder:
            holder, since = selected, now
        job = queue.get(selected)
        if job is None or job['future'].done():
            holder = None
            continue
        try:
            native_state = job.get('native')
            native_prefilling = (
                isinstance(native_state, dict)
                and isinstance(native_state.get('tokens'), list)
                and int(native_state.get('prefill_position') or 0) < len(native_state['tokens'])
            )
            pending = None if native_prefilling else job['yield_check']()
            if pending:
                raise injection.ContextInjected(pending)
            if job['backend']['mode'] == 'step':
                lock = service['backend_locks'].setdefault(name, asyncio.Lock())
                async with lock, background.claim(service, job['backend']):
                    if job['future'].done() or job.get('paused'):
                        continue
                    obs = job.setdefault('step_observation', {'timing': {}})
                    obs['stage'] = 'processing'
                    obs['timing'].setdefault('dispatch', time.time() - job.get('queued_at', time.time()))
                    trace = control_socket.step_observation.set(obs)
                    sink = throughput.bind(service.get('throughput'), job['owner'])
                    before_generated, before_prefill, before_position = _native_progress_counts(job.get('native'))
                    step_started = time.monotonic()
                    blocked_first = False
                    try:
                        result = await model.step(job['backend'], job.get('client',job['owner']), job['body'], job['native'], job['emit'])
                        blocked_first = bool(result.get('blocked'))
                        if result.get('blocked') and job['backend'].get('adapter') == 'cointos_scheduler.control_socket':
                            reclaimed = await cache_snapshots.release_idle_resident(service, job['backend'], job['owner'], name)
                            if not reclaimed:
                                protected = {control_socket.owner(other['backend'], other.get('client', other['owner']))
                                             for other in queue.values() if not other['future'].done() and not other.get('paused')
                                             and other['backend'].get('adapter') == 'cointos_scheduler.control_socket'}
                                reclaimed = await cache_snapshots.release_inactive_resident(service, job['backend'], protected, job['owner'])
                            if reclaimed:
                                result = await model.step(job['backend'], job.get('client',job['owner']), job['body'], result['state'], job['emit'])
                    finally:
                        obs.pop('stage', None)
                        control_socket.step_observation.reset(trace)
                        throughput.unbind(sink)
                    if admission_pool is not None:
                        admission_pool.mark_served(job['id'])
                    _record_local_agent_served(service, job)
                    if job['backend'].get('location') == 'local' and not blocked_first and not result.get('blocked'):
                        after_generated, after_prefill, after_position = _native_progress_counts(result.get('state'))
                        generated_delta = max(0, after_generated - before_generated)
                        prefill_delta = max(0, after_prefill - before_prefill) or max(0, after_position - before_position)
                        window_seconds = float(service['config'].get(
                            'local_agent_overload_window_seconds', local_agents.DEFAULT_OVERLOAD_WINDOW_SECONDS))
                        samples = service.setdefault('local_agents_samples', [])
                        step_now = time.time()
                        step_elapsed = time.monotonic() - step_started
                        local_agents.record_step(
                            samples,
                            now=step_now, owner=job.get('owner'),
                            seconds=step_elapsed,
                            prefill=prefill_delta, generated=generated_delta,
                            cache_reset=bool(result.get('cache_reset')),
                            window_seconds=window_seconds,
                        )
                        _record_slow_prefill_step(
                            service, step_now,
                            prefill_seconds=step_elapsed if (not generated_delta and (prefill_delta > 0 or result.get('cache_reset'))) else 0.0,
                            decode_seconds=step_elapsed if generated_delta > 0 else 0.0,
                        )
                        if (prefill_delta > 0 or result.get('cache_reset')) and not (service.get('local_agents_status') or {}).get('overloaded'):
                            ratio = float(service['config'].get(
                                'local_agent_overload_prefill_ratio', local_agents.DEFAULT_OVERLOAD_PREFILL_RATIO))
                            if local_agents.prefill_grind(samples, now=step_now, window_seconds=window_seconds, prefill_ratio=ratio)[0]:
                                _notify_local_agents(service)
                if result.get('blocked'):
                    job['retry_at'] = time.monotonic() + service['config']['poll_seconds']
                job['native'] = result['state']
                if job['backend'].get('snapshots') and isinstance(result.get('snapshot'), (bytes, bytearray)):
                    job['kv_snapshot'] = bytes(result['snapshot'])
                    if admission_pool is not None:
                        admission_pool.set_snapshot(job['id'], job['kv_snapshot'])
                inference_control.progress(service,job,result)
                # The next step consumes job['native'] directly. Restart always
                # reissues uncertain work from the request, never from a partial decode.
                if result.get('adjustments'):
                    with store.transaction(service['root']) as db:
                        selected_instance = store.require(db, 'instances', job['owner'])
                        store.emit(db, job['owner'], 'inference.setting_adjusted', {
                            'id': job['id'],
                            'backend': selected_instance.get('backend'),
                            'adjustments': result['adjustments'],
                        })
                done = result['done']
            else:
                if job.get('request_metrics') is not None:
                    job['request_metrics']['live']['phase'] = 'active'
                async with background.claim(service, job['backend']):
                    if job['future'].done() or job.get('paused'):
                        continue
                    await _forward_request_mode(service, name, job)
                if admission_pool is not None:
                    admission_pool.mark_served(job['id'])
                _record_local_agent_served(service, job)
                done = True
            if done:
                # External native clients have no worker completion event.
                # Their last completed inference is the local cache boundary.
                if not any(other['owner'] == job['owner'] and other['id'] != selected and not other['future'].done()
                           for other in queue.values()):
                    with store.transaction(service['root']) as db:
                        current = cache_snapshots.instance_metadata(db, job['owner'])
                        if (current and current.get('driver') == 'external'
                                and cache_snapshots.supported(service, current) and cache_snapshots.eligible(db, current)):
                            cache_snapshots.request(db, current, 'inference:' + job['id'])
                    _notify_maintain(service)
                if not job['future'].done():
                    job['future'].set_result(None)
                _dequeue_job(service, name, selected)
                holder = None
        except Exception as error:
            # ContextInjected is a normal yield to the next input. The
            # resident stays bound and select verifies the new exact prefix.
            resident_yield = (isinstance(error, injection.ContextInjected)
                              and job['backend'].get('resident_injection')
                              and job['backend'].get('prefix_selection'))
            if job['backend']['mode'] == 'step' and not resident_yield:
                await cache_snapshots.capture_interrupted(service, job, name)
            if not job['future'].done():
                job['future'].set_exception(error)
            _dequeue_job(service, name, selected)
            holder = None
    finally:
        if reader is not None:
            reader.close()
        watcher.unsubscribe(dirty)


def _persist_chunks(root, ident, chunks):
    with store.transaction(root) as db:
        for attempt,data in chunks:
            store.emit(db,ident,'chunk',{'attempt':attempt,'chunk':data.decode()})


class _ChunkReceipts:
    """Bounded ordered diagnostics; the wire waits only at the buffer cap."""
    def __init__(self,root,ident):
        self.root,self.ident=root,ident
        self.pending=[];self.size=0
        self.lock=asyncio.Lock();self.stopped=asyncio.Event();self.wake=asyncio.Event()
        self.task=asyncio.create_task(self._run())

    async def _run(self):
        while True:
            try:await asyncio.wait_for(self.wake.wait(),.025)
            except asyncio.TimeoutError:pass
            self.wake.clear()
            try:await self.flush()
            except Exception:
                if self.stopped.is_set():raise
                await asyncio.sleep(.025)  # retain the ordered batch and retry transient storage errors
            if self.stopped.is_set():return

    async def add(self,attempt,data):
        self.pending.append((attempt,data));self.size+=len(data)
        if self.size>=8192 or len(self.pending)>=32:self.wake.set()
        if self.size>=65536 or len(self.pending)>=256:await self.flush()

    async def flush(self):
        async with self.lock:
            if not self.pending:return
            batch=self.pending;self.pending=[];self.size=0
            commit=asyncio.create_task(asyncio.to_thread(_persist_chunks,self.root,self.ident,batch))
            try:await asyncio.shield(commit)
            except asyncio.CancelledError:
                # A thread cannot be cancelled: settle it before deciding whether to retry.
                try:await commit
                except Exception:
                    self.pending=batch+self.pending
                    self.size=sum(len(data) for _,data in self.pending)
                    raise
                raise
            except Exception:
                self.pending=batch+self.pending
                self.size=sum(len(data) for _,data in self.pending)
                raise

    async def _close(self):
        self.stopped.set();self.wake.set()
        try:await self.task
        except Exception:pass  # final drain retries the retained batch even after a background error
        await self.flush()

    async def close(self):
        drain=asyncio.create_task(self._close())
        try:await asyncio.shield(drain)
        except asyncio.CancelledError:
            await drain
            raise


def _persist_metrics(root, ident, telemetry, started_at):
    with store.transaction(root) as db:
        observed=store.get(db,'inference',ident)
        state=observed['state'] if observed else 'unknown'
        if observed:
            if observed['state']=='running':
                observed['state']='uncertain'
                store.put(db,'inference',ident,observed)
            state=observed['state']
        summary=metrics.finish(telemetry,time.time()-started_at,state)
        if observed:
            store.put(db,'metrics',ident,summary)
        return summary


def _project_with_fallback(body, request, *, native_anchor_offset=None):
    try:
        return context.project(body, request, native_anchor_offset=native_anchor_offset)
    except ValueError:
        return context._retain_native(body, request)


def _context_episode(root, instance, active, body, now):
    """Retain one cold projection boundary; policy comes from the caller packet."""
    with store.transaction(root) as db:
        packet=context.validate(active['context'])
        enabled=packet.get('continuation_seconds',0)>0 and not packet.get('preserve_native_history',False)
        episode=store.get(db,'context_episodes',instance['id'])
        # Recency is an admission decision, not a deadline for an in-flight
        # turn. Retain its selected anchor across tools, pauses and replacement.
        selected=active
        prior=None
        if enabled:
            admitted=episode is not None and episode.get('active_request') == active['id']
            receipt={} if admitted else store.get(db,'contexts',instance['id']) or {}
            anchor=episode['request'] if episode else receipt.get('anchor_request',receipt.get('request'))
            prior=store.get(db,'requests',anchor) if anchor else None
            if prior is not None:
                if admitted or (episode and receipt.get('request') == active['id']
                                and receipt.get('anchor_request') == prior['id']):
                    selected=prior
                else:
                    last=db.execute("SELECT MAX(at) FROM events INDEXED BY events_owner_kind_seq "
                                    "WHERE owner=? AND kind='request.complete'",(instance['id'],)).fetchone()[0]
                    selected=context.continuation_request(active,prior,last,now)
        key=store.digest([instance['id'],selected['id']])
        compacted=store.get(db,'compactions',key)
        if enabled:
            if episode and selected['id']==episode['request']:
                offset=episode['native_offset']
            else:
                # A legacy receipt can still supply the original native boundary.
                if compacted or (body.get('runtime_purpose')=='compaction' and not (episode is None and selected is prior)):
                    offset=None
                else:
                    try:offset=context.native_offset(body,selected)
                    except ValueError:offset=-1  # Keep native working state through the visible projection fallback.
                episode={'request':selected['id'],'native_offset':offset}
            episode={**episode,'active_request':active['id']}
            store.put(db,'context_episodes',instance['id'],episode)
        else:
            offset=None
            if episode:db.execute("DELETE FROM records WHERE kind='context_episodes' AND id=?",(instance['id'],))
        return selected,offset,key,compacted


async def _wait_for_input(service, ident, request):
    """A blocked tool/transport retry cannot spend inference while the job waits."""
    watcher=lifecycle_push.get_watcher(service)
    dirty=watcher.subscribe()
    task=asyncio.current_task()
    service['inference_tasks'].add(task)
    waited=False
    try:
        while not service['closing']:
            dirty.clear()
            if request.transport is None or request.transport.is_closing():raise asyncio.CancelledError()
            with contextlib.closing(store.reader(service['root'])) as db:
                current=store.require_instance_metadata(db,ident)
                admitted=False
                if current.get('blocking_wait') and current.get('awaiting_event'):
                    baseline=current.get('wait_after_requests',[])
                    admitted=any(key not in baseline and stamp for key,stamp in db.execute(
                        "SELECT id,json_extract(body,'$.admitted_at') FROM records "
                        "WHERE kind='requests' AND json_extract(body,'$.instance')=?", (ident,)))
            if admitted:
                with store.transaction(service['root']) as db:
                    latest=store.require(db,'instances',ident)
                    if latest.get('wait_after_requests')==baseline:
                        latest.pop('awaiting_event',None);latest.pop('blocking_wait',None)
                        store.put(db,'instances',ident,latest)
                    current=latest
            if current['state'] in ('deleted','stopped','exhausted','complete'):
                raise web.HTTPForbidden(text='instance is unavailable')
            if not (current.get('blocking_wait') and current.get('awaiting_event')):
                return waited
            waited=True
            await dirty.wait()
        raise asyncio.CancelledError()
    finally:
        watcher.unsubscribe(dirty)
        service['inference_tasks'].discard(task)


def _record_context(root, instance, selected, native_body, projected):
    """Compare prompt components using hashes only; this does not establish a cache hit."""
    count = projected.get('runtime_prefix_messages')
    if not count:
        return
    leading = []
    for message in native_body['messages']:
        if message.get('role') not in ('system', 'developer'):
            break
        leading.append(message)
    components = {'native_system_digest': store.digest(leading),
                  'tools_digest': store.digest(native_body.get('tools')),
                  'packet_digest': projected.get('runtime_context_digest')}
    with store.transaction(root) as db:
        prior = store.get(db, 'contexts', instance['id']) or {}
        changes = {key.removesuffix('_digest'): prior[key] != value if key in prior else None
                   for key, value in components.items()}
        store.put(db, 'contexts', instance['id'], {
            'request': instance.get('active_request'),
            'prefix_messages': count, 'total_messages': len(projected['messages']),
            'anchor_request': selected['id'] if selected else None,
            'anchor_fallback': projected.get('runtime_context_anchor_fallback'),
            'prefix_digest': store.digest({'messages': projected['messages'][:count],
                                         'tools': projected.get('tools')}),
            **components, 'native_system_messages': len(leading),
            'component_changes': changes, 'compared_to_request': prior.get('request'),
            'compared_to_at': prior.get('at'), 'at': time.time()})


async def _await_generation(future, request):
    # No token is written during prefill, so response.write cannot discover a
    # disconnected client. Stop its queued/native job before spending more GPU.
    while not future.done():
        if request.transport is None or request.transport.is_closing():
            future.cancel()
            raise asyncio.CancelledError()
        await asyncio.wait({future}, timeout=0.1)
    return future.result()


async def inference(request, service):
    supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
    token_cache = service.setdefault('token_cache', {})
    with contextlib.closing(store.reader(service['root'])) as db:
        cached_ident = token_cache.get(supplied)
        if cached_ident is not None and hmac.compare_digest(supplied, instance_token(service, cached_ident)):
            ident = cached_ident
        else:
            ident = next((row[0] for row in db.execute("SELECT id FROM records WHERE kind='instances'")
                          if hmac.compare_digest(supplied, instance_token(service, row[0]))), None)
            if ident is not None:
                token_cache[supplied] = ident
        instance = store.require(db, 'instances', ident) if ident is not None else None
        if instance is None or instance['state'] in ('deleted', 'stopped', 'paused', 'exhausted', 'complete') or instance.get('exhausted'):
            raise web.HTTPForbidden(text='instance is unavailable')
        fault = backend_error(service, instance)
        if fault or instance.get('backend_signature') != backend_signature(service['config']['backends'][instance['backend']]):
            raise web.HTTPServiceUnavailable(text=fault or 'backend configuration is being refreshed')
        backend = service['config']['backends'][instance['backend']]
        if privacy.policy(instance.get('privacy'))['completed_turns'] == 'discard':
            backend={**backend,'snapshots':False}
    body = await request.json()
    if not isinstance(body.get('messages'), list):
        raise ValueError('messages must be a list')
    if (instance.get('blocking_wait') and instance.get('awaiting_event')
            and await _wait_for_input(service,instance['id'],request)):
        # The admitted native event is now pending. Finish the stale pre-event
        # retry without generation so native can consume it before its next call.
        if body.get('stream'):
            chunk={'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}
            return web.Response(body=('data: '+json.dumps(chunk)+'\n\ndata: [DONE]\n\n').encode(),content_type='text/event-stream')
        return web.json_response({'choices':[{'index':0,'message':{'role':'assistant','content':''},'finish_reason':'stop'}]})
    active = None
    if instance.get('active_request'):
        with contextlib.closing(store.reader(service['root'])) as db:
            active = store.get(db, 'requests', instance['active_request'])
    native_body = body
    compacting = body.get('runtime_purpose') == 'compaction'
    selected=active
    # Direct native UI turns still belong to the retained managed episode.
    # Absence of a queued scheduler input must not resurrect pre-episode history.
    if (not (active and active.get('context')) and instance.get('driver') != 'external' and not (
            request.headers.get('X-OpenCode-Session-Id') and request.headers['X-OpenCode-Session-Id'] != instance.get('session'))):
        with contextlib.closing(store.reader(service['root'])) as db:
            episode = store.get(db, 'context_episodes', instance['id'])
            anchor_key = (episode or {}).get('request')
            if not anchor_key:
                previous = store.get(db, 'contexts', instance['id']) or {}
                anchor_key = previous.get('anchor_request')
            anchor = store.get(db, 'requests', anchor_key) if anchor_key else None
            compacted = store.get(db, 'compactions', store.digest([instance['id'], anchor['id']])) if anchor else None
        if anchor and anchor.get('context'):
            selected = anchor
            body = (context.for_compaction(body, anchor) if compacting else
                    context.after_compaction(body, anchor) if compacted else
                    _project_with_fallback(body, anchor, native_anchor_offset=(episode or {}).get('native_offset')))
    if active and active.get('context'):
        selected,anchor_offset,compaction_key,compacted=await asyncio.to_thread(
            _context_episode,service['root'],instance,active,body,time.time())
        body = (context.for_compaction(body,selected) if compacting else
                context.after_compaction(body,selected) if compacted else
                _project_with_fallback(body,selected,native_anchor_offset=anchor_offset))
    external=instance.get('driver')=='external'
    session_id=(request.headers.get('X-OpenCode-Session-Id') or '').strip() or None
    parent_session_id=(request.headers.get('X-OpenCode-Parent-Session-Id') or '').strip() or None
    if external:
        client_key=(request.headers.get('X-Agent-Client') or '').strip() or None
        if session_id and (parent_session_id or not client_key):
            client_key=f'{client_key}:{session_id}' if client_key else session_id
    else:
        primary_session=instance.get('session')
        if session_id and (parent_session_id or (primary_session and session_id!=primary_session)):
            client_key=f'session:{session_id}'
        else:
            client_key=None
    scheduling_client=instance['id']+':client:'+store.digest(client_key)[:24] if client_key else instance['id']
    if compacting:
        scheduling_client += ':client:compaction'
    body.setdefault('user', scheduling_client)
    body['runtime_instance'] = scheduling_client
    _record_context(service['root'], instance, selected, native_body, body)
    replay_key=request.headers.get('Idempotency-Key') or store.identifier('inference') if external else None
    ident = store.digest([instance['id'], instance.get('active_request'), instance['generation'], body,*([replay_key] if external else [])])
    inflight = service.setdefault('inflight', {})
    if ident in inflight:
        watcher = lifecycle_push.get_watcher(service)
        dirty = watcher.subscribe()
        try:
            while ident in inflight:
                dirty.clear()
                waiter = inflight[ident]
                if service['closing'] or request.transport is None or request.transport.is_closing():
                    return web.json_response({'error': {'message': 'inference interrupted while waiting for in-flight attempt'}}, status=503)
                if _instance_unavailable(service, instance['id']):
                    raise web.HTTPForbidden(text='instance is unavailable')
                await _wait_pool_signal(waiter, dirty, timeout=1.0)
        finally:
            watcher.unsubscribe(dirty)
    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream' if body.get('stream') else 'application/json'})
    retry_delay = 0.0
    log_stream = service['config'].get('stream_log', True) and privacy.diagnostics(instance)
    with store.transaction(service['root']) as db:
        prior = store.get(db, 'inference', ident)
        if prior and prior['state'] == 'complete' and log_stream:
            chunks = _replay_chunks(db, ident, prior) or None
        else:
            chunks = None
        if chunks is None:
            retry_at = float((prior or {}).get('retry_at') or 0)
            retry_delay = max(0.0, retry_at - time.time())
            attempt = int((prior or {}).get('attempt', 0)) + 1
            failures = int((prior or {}).get('failures', 0))
            record = {**(prior or {}), 'id': ident, 'instance':instance['id'], 'state': 'running', 'native': None, 'attempt': attempt, 'failures': failures}
            record.pop('progress_at', None)
            store.put(db, 'inference', ident, record)
    if chunks is not None:
        await response.prepare(request)
        for chunk in chunks:
            await response.write(chunk.encode())
        await response.write_eof()
        return response
    done_event = asyncio.Event()
    inflight[ident] = done_event
    current_task = asyncio.current_task()
    service['inference_tasks'].add(current_task)
    started_at = time.time()
    telemetry = metrics.new(ident, instance['id'], instance['backend'], backend['location'],
                            cache_identity=store.digest(scheduling_client))
    backend = _backend_for_messages(backend, instance['backend'], body['messages'])
    request_metrics = backend['mode'] == 'request' and backend['location'] == 'local'
    if request_metrics:
        service.setdefault('request_metrics', {})[ident] = telemetry
    receipts=_ChunkReceipts(service['root'],ident) if log_stream else None
    max_in_call_attempts = max(1, int(service['config'].get('inference_retry_attempts', 3)))
    local_attempt = 0
    active_pool = None
    active_future = None
    try:
        if retry_delay > 0:
            if not await _sleep_paced(service, instance['id'], request, retry_delay):
                if _instance_unavailable(service, instance['id']):
                    raise web.HTTPForbidden(text='instance is unavailable')
                return web.json_response({'error': {'message': 'inference retry cancelled during backoff', 'retryable': True}}, status=503)
        while True:
            local_attempt += 1
            if _instance_unavailable(service, instance['id']):
                raise web.HTTPForbidden(text='instance is unavailable')
            phase = {'tool': False, 'terminal':False, 'delivered_terminal':False, 'tail': b'', 'id': 'runtime-context-injection'}
            def yield_check():
                if backend['location'] != 'local' or not body.get('stream') or compacting or phase['tool']:
                    return []
                return injection.pending(service, instance, started_at)
            next_progress = time.monotonic() + 30
            def observe(data):
                before = telemetry['live']['stream_tokens']
                before_pf = telemetry['live'].get('prefill_tokens') or 0
                before_ms = telemetry.get('_prefill_ms') if before_pf else 0
                metrics.observe(telemetry, data, time.time() - started_at)
                if request_metrics and service.get('throughput') is not None:
                    count = telemetry['live']['stream_tokens'] - before
                    if count:
                        service['throughput'].record(instance['id'], count)
                    after_pf = telemetry['live'].get('prefill_tokens') or 0
                    pf_delta = after_pf - before_pf
                    if pf_delta > 0:
                        pos = (telemetry['live'].get('cache_tokens') or 0) + after_pf
                        after_ms = telemetry.get('_prefill_ms')
                        seconds = None
                        if before_ms is not None and after_ms is not None and after_ms > before_ms:
                            seconds = (after_ms - before_ms) / 1000
                        service['throughput'].record_prefill(
                            instance['id'], int(pf_delta), seconds=seconds,
                            position=pos, total=telemetry['live'].get('prompt_tokens'),
                        )

            async def emit(data):
                nonlocal next_progress
                observe(data)
                terminal = phase['terminal']
                for line in data.splitlines():
                    if line.startswith(b'data:'):
                        raw = line[5:].strip()
                        if raw == b'[DONE]':
                            terminal = True
                        elif raw:
                            item = json.loads(raw)
                            phase['id'] = item.get('id', phase['id'])
                            for choice in item.get('choices', []):
                                if choice.get('delta', {}).get('tool_calls'):
                                    phase['tool'] = True
                                terminal = terminal or bool(choice.get('finish_reason'))
                phase['terminal']=terminal
                if not response.prepared:
                    await response.prepare(request)
                # Transport receipts supplement, rather than replace, the native session store.
                if receipts:
                    await receipts.add(attempt,data)
                elif data and time.monotonic() >= next_progress:
                    # Cover long streams without native deltas (e.g. compaction).
                    with store.transaction(service['root']) as db:
                        db.execute("""UPDATE records SET body=json_set(body,'$.progress_at',?)
                            WHERE kind='inference' AND id=?""", (time.time(), ident))
                    next_progress = time.monotonic() + 30
                await response.write(data)
                phase['delivered_terminal'] = terminal
                phase['tail'] = (phase['tail'] + data)[-4:]
                if not phase['terminal'] and telemetry['live'].get('phase') != 'prefill':
                    pending = yield_check()
                    if pending:
                        raise injection.ContextInjected(pending)
            try:
                if backend['mode'] == 'request' and (backend.get('upstream_scheduler') or (backend['location'] == 'hosted' and not backend.get('pool'))):
                    telemetry['live']['phase'] = 'active'
                    async with background.claim(service, backend):
                        await model.forward(backend, body, emit)
                else:
                    pool = pool_name(backend, instance['backend'])
                    if pool not in service['pools']:
                        service['pools'][pool] = {}
                        service['pool_tasks'].append(asyncio.create_task(dispatch_pool(service, pool)))
                    future = asyncio.get_running_loop().create_future()
                    future.add_done_callback(lambda _f, p=pool: _notify_pool(service, p))
                    active_pool, active_future = pool, future
                    service['pools'][pool][ident] = {'id': ident, 'owner': instance['id'], 'backend': backend, 'body': body,
                        'queued_at': time.time(),
                        'step_observation': {'timing': telemetry.setdefault('step_seconds', {})},
                        'purpose': 'compaction' if compacting else 'generation',
                        'message_shapes': [{'role': m.get('role') if m.get('role') in ('system','developer','user','assistant','tool','function') else 'unknown',
                                            'kind': type(m.get('content')).__name__,
                                            'chars': len(str(m.get('content', ''))),
                                            'anchor': bool(selected and selected.get('text') and selected['text'] in str(m.get('content','')))}
                                           for m in body.get('messages', [])],
                        'client':scheduling_client,
                        'request_metrics': telemetry if request_metrics else None,
                        'observe': observe,
                        **scheduling_tier(service, instance),
                        'future': future, 'emit': emit, 'yield_check': yield_check, 'native': None}
                    if backend.get('location') == 'local' and instance.get('local_admission') != 'active':
                        reconcile_local_agents(service)
                    if 'background' in service:
                        service['background'].changed()
                    _notify_pool(service, pool)
                    await _await_generation(future, request)
                    active_pool, active_future = None, None
                if receipts:await receipts.flush()
                with store.transaction(service['root']) as db:
                    record = store.require(db, 'inference', ident)
                    record.update(state='complete', attempt=attempt, failures=0, completed_at=time.time())
                    record.pop('native', None)
                    record.pop('retry_at', None)
                    record.pop('last_error', None)
                    store.put(db, 'inference', ident, record)
                    if compacting and active and active.get('context'):
                        store.put(db, 'compactions', compaction_key, {'request': active['id'], 'accepted_at': time.time()})
                if not response.prepared:
                    await response.prepare(request)
                await response.write_eof()
                break
            except injection.ContextInjected as error:
                if receipts:await receipts.flush()
                # The partial assistant text/reasoning is already in the native session.
                # Native pending input is inserted next; no instruction to switch tasks is added.
                tail = {'id': phase['id'], 'object': 'chat.completion.chunk', 'model': backend['model'],
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}
                separator = b'' if not phase['tail'] or phase['tail'].endswith((b'\n\n', b'\r\n\r\n')) else b'\n' if phase['tail'].endswith(b'\n') else b'\n\n'
                ending = separator + ('data: ' + json.dumps(tail) + '\n\ndata: [DONE]\n\n').encode()
                if not response.prepared:
                    await response.prepare(request)
                with store.transaction(service['root']) as db:
                    if log_stream:
                        store.emit(db, ident, 'chunk', {'attempt': attempt, 'chunk': ending.decode()})
                    record = store.require(db, 'inference', ident)
                    record.update(state='complete', attempt=attempt, failures=0, completed_at=time.time(), yielded_for=error.args[0])
                    record.pop('native', None)
                    record.pop('retry_at', None)
                    record.pop('last_error', None)
                    store.put(db, 'inference', ident, record)
                    store.emit(db, instance['id'], 'context.injected', {'inputs': error.args[0], 'boundary': 'text-or-native-step'})
                await response.write(ending)
                await response.write_eof()
                break
            except model.ContextLengthExceededError as error:
                if receipts:await receipts.flush()
                with store.transaction(service['root']) as db:
                    record = store.require(db, 'inference', ident)
                    record.update(state='failed', last_error=str(error) if privacy.diagnostics(instance) else type(error).__name__, last_error_at=time.time())
                    record.pop('native', None)
                    store.put(db, 'inference', ident, record)
                    from . import native_events
                    native_events.failure(db, instance, {'code': 'context_length_exceeded'},
                                          request=(active or {}).get('id'), native_type='gateway.context_rejected', terminal=False)
                err_payload = {
                    'error': {
                        'message': str(error),
                        'code': 'context_length_exceeded',
                        'type': 'invalid_request_error',
                        'param': 'messages'
                    }
                }
                if not response.prepared:
                    return web.json_response(err_payload, status=400)
                if body.get('stream'):
                    with contextlib.suppress(ConnectionError):
                        await response.write(('data: ' + json.dumps(err_payload) + '\n\n').encode())
                        await response.write_eof()
                break
            except web.HTTPException:
                raise
            except Exception as error:
                if receipts:await receipts.flush()
                # Native consumers may close immediately after the finish frame,
                # before the upstream's trailing newline/[DONE]. That is a
                # completed turn, not an inference failure requiring recovery.
                if isinstance(error, ConnectionError) and phase['delivered_terminal']:
                    with store.transaction(service['root']) as db:
                        record = store.require(db, 'inference', ident)
                        record.update(state='complete', attempt=attempt, failures=0, completed_at=time.time())
                        for key in ('native', 'retry_at', 'last_error'):record.pop(key, None)
                        store.put(db, 'inference', ident, record)
                        if compacting and active and active.get('context'):
                            store.put(db, 'compactions', compaction_key, {'request': active['id'], 'accepted_at': time.time()})
                    break
                if active_pool is not None:
                    _dequeue_job(service, active_pool, ident)
                    active_pool, active_future = None, None
                failures += 1
                delay = _retry_delay(service['config'], failures)
                retry_after = getattr(error, 'retry_after', None)
                if (
                    isinstance(retry_after, (int, float))
                    and not isinstance(retry_after, bool)
                    and math.isfinite(retry_after)
                    and retry_after > 0
                ):
                    max_retry_after = float(service['config'].get(
                        'max_retry_after_seconds',
                        max(60.0, float(service['config'].get('retry_max_seconds', 5.0)))
                    ))
                    delay = max(delay, min(float(retry_after), max_retry_after))
                transient = _is_transient_inference_error(error)
                can_retry_in_call = (
                    not response.prepared
                    and not service['closing']
                    and local_attempt < max_in_call_attempts
                    and transient
                )
                with store.transaction(service['root']) as db:
                    record = store.require(db, 'inference', ident)
                    record.update(
                        state='uncertain',
                        attempt=attempt,
                        failures=failures,
                        last_error=str(error) if privacy.diagnostics(instance) else type(error).__name__,
                        last_error_at=time.time(),
                        retry_at=time.time() + delay,
                    )
                    store.put(db, 'inference', ident, record)
                    from . import inference_health as _inference_health
                    store.emit(db, instance['id'], 'inference.error', {
                        'id': ident,
                        'backend': instance['backend'],
                        'reason': _inference_health.category(error),
                        'attempt': attempt,
                        'failures': failures,
                        'error': str(error) if privacy.diagnostics(instance) else type(error).__name__,
                        'transient': transient,
                        'retrying': can_retry_in_call,
                        'retry_after': delay,
                    })
                if can_retry_in_call:
                    if await _sleep_paced(service, instance['id'], request, delay):
                        attempt += 1
                        with store.transaction(service['root']) as db:
                            record = store.require(db, 'inference', ident)
                            record.update(state='running', attempt=attempt, native=None)
                            store.put(db, 'inference', ident, record)
                        continue
                    if _instance_unavailable(service, instance['id']):
                        raise web.HTTPForbidden(text='instance is unavailable')
                err_message = (
                    f'inference interrupted ({error}); automatic retry permitted'
                    if transient else f'inference failed ({error})'
                )
                if not response.prepared:
                    headers = {'Retry-After': str(max(1, int(round(delay))))} if transient else None
                    # If a client ignores retryable=false and keeps replaying a
                    # non-transient refusal, escalate to HTTP 400 to stop the loop.
                    status_code = 400 if (not transient and failures >= 3) else 502
                    err_body = {'message': err_message, 'retryable': transient, **({'retry_after': delay} if transient else {})}
                    if status_code == 400:
                        err_body.update(type='invalid_request_error', code='provider.invalid-request')
                    return web.json_response(
                        {'error': err_body},
                        status=status_code,
                        headers=headers,
                    )
                if body.get('stream'):
                    with contextlib.suppress(ConnectionError):
                        await response.write(('data: ' + json.dumps({'error': {'message': err_message, 'retryable': transient}}) + '\n\n').encode())
                        await response.write_eof()
                break
    finally:
        if service.get('throughput') is not None:
            service['throughput'].set_phase(instance['id'], None)
        if request_metrics:
            service.get('request_metrics', {}).pop(ident, None)
        if active_pool is not None:
            _dequeue_job(service, active_pool, ident)
        if active_future is not None and not active_future.done():
            active_future.cancel()
        if compacting:
            await _release_compaction_resident(service, instance, instance['backend'], scheduling_client)
        try:
            if receipts:await receipts.close()
        finally:
            try:
                summary=await asyncio.to_thread(_persist_metrics,service['root'],ident,telemetry,started_at)
                # Request-mode local engines have no step telemetry. Keep the last
                # completed usage per owner so context guards avoid scanning all
                # persisted metrics records on every check.
                if isinstance(summary,dict):
                    service.setdefault('instance_usage',{})[instance['id']]={
                        'prompt_tokens':summary.get('prompt_tokens'),
                        'completion_tokens':summary.get('completion_tokens'),
                        'total_tokens':summary.get('total_tokens'),
                        'cached_tokens':summary.get('cached_tokens'),
                        'state':summary.get('state'),
                        'at':summary.get('recorded_at') or time.time(),
                    }
                    # Feed HTTP /v1/chat/completions local request timings into
                    # local_agents overload detection so prefill thrashing benches
                    # excess local agents just like native step mode.
                    if backend.get('location') == 'local' and backend.get('adapter') != 'cointos_scheduler.control_socket':
                        wall_s = float(summary.get('wall_seconds') or 0.0)
                        pf_s = summary.get('prefill_seconds')
                        if pf_s is None:
                            pf_s = summary.get('first_output_seconds')
                        dec_s = summary.get('generation_seconds')
                        if dec_s is None and pf_s is not None:
                            dec_s = max(0.0, wall_s - float(pf_s))
                        prompt_toks = int(summary.get('prompt_tokens') or 0)
                        cached_toks = int(summary.get('cached_tokens') or 0)
                        uncached_pf = max(0, prompt_toks - cached_toks)
                        gen_toks = int(summary.get('completion_tokens') or 0)
                        cache_reset = prompt_toks >= 8192 and cached_toks == 0
                        window_s = float(service['config'].get(
                            'local_agent_overload_window_seconds', local_agents.DEFAULT_OVERLOAD_WINDOW_SECONDS))
                        samples = service.setdefault('local_agents_samples', [])
                        sample_now = time.time()
                        local_agents.record_step(
                            samples, now=sample_now, owner=instance['id'],
                            seconds=wall_s, prefill=uncached_pf, generated=gen_toks,
                            cache_reset=cache_reset, window_seconds=window_s,
                            prefill_seconds=pf_s, decode_seconds=dec_s,
                        )
                        _record_slow_prefill_step(
                            service, sample_now,
                            prefill_seconds=float(pf_s or 0.0) if (uncached_pf > 0 or cache_reset or (pf_s and float(pf_s) >= 1.0)) else 0.0,
                            decode_seconds=float(dec_s or 0.0),
                        )
                        if (uncached_pf > 0 or cache_reset or (pf_s and float(pf_s) >= 1.0)) and not (service.get('local_agents_status') or {}).get('overloaded'):
                            ratio = float(service['config'].get(
                                'local_agent_overload_prefill_ratio', local_agents.DEFAULT_OVERLOAD_PREFILL_RATIO))
                            if local_agents.prefill_grind(samples, now=sample_now, window_seconds=window_s, prefill_ratio=ratio)[0]:
                                _notify_local_agents(service)
            finally:
                if inflight.get(ident) is done_event:inflight.pop(ident,None)
                done_event.set()
                service['inference_tasks'].discard(current_task)
    return response

async def handle(request):
    service = request.app['service']
    try:
        if request.path == '/health':
            return web.json_response({'ok': True, 'version': '0.1.0'})
        if request.path == '/v1/chat/completions':
            return await inference(request, service)
        if not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + service['token']):
            raise web.HTTPUnauthorized()
        parts = request.path.strip('/').split('/')
        body = await request.json() if request.can_read_body else {}
        if parts == ['background']:
            if request.method == 'POST':
                return web.json_response(service['background'].submit(body))
            if request.method == 'GET':
                return web.json_response(service['background'].snapshot(details=True))
        if len(parts) == 3 and parts[0] == 'background' and parts[2] == 'stop' and request.method == 'POST':
            return web.json_response(service['background'].stop(parts[1]))
        if parts == ['capabilities']:
            return web.json_response({'execution_protocol': 2, 'input_modes': ['inject','queue'], 'context_versions': [1],
                'history_formats': ['openai-text.v1', 'opencode.projected.v1'],
                'job_completion_modes': ['turn','explicit'], 'wait_control': 1, 'lifecycle_policy': 1,'execution_status_versions':[1],'control_protocol':1,'lifecycle_push_versions':[1]})
        if parts == ['metrics']:
            return web.json_response(metrics.snapshot(service['root']))
        if parts == ['scheduler']:
            return web.json_response(inference_control.apply(service,body) if request.method=='POST' else inference_control.settings(service))
        if parts == ['telemetry']:
            return web.json_response(inference_control.snapshot(service))
        if parts == ['telemetry', 'stream'] and request.method == 'GET':
            return await throughput_stream(service, request)
        if parts == ['backends']:
            from . import inference_health
            backends = service['config']['backends']
            advertised = inference_health.advertised(service['root'], {
                name: {key: value for key, value in info.items() if 'key' not in key and key != 'provider_config'}
                for name, info in backends.items()
            })
            local_name = request.query.get('observe_local')
            if local_name in advertised and backends[local_name].get('location') == 'local':
                from . import provider_budget
                advertised[local_name]['serving'] = await asyncio.to_thread(
                    provider_budget.observe_local_models, backends[local_name])
            return web.json_response(advertised)
        if parts == ['backends', 'budget'] and request.method == 'POST':
            from . import provider_budget
            ids = body.get('backend_ids')
            if not isinstance(ids, list) or any(not isinstance(key, str) for key in ids):
                raise ValueError('backend_ids must be a list of backend IDs')
            include_prices = body.get('include_prices', True)
            if type(include_prices) is not bool:
                raise ValueError('include_prices must be a boolean')
            providers = await asyncio.to_thread(
                provider_budget.describe, service['config'], dict.fromkeys(ids),
                include_prices=include_prices)
            if 'local' in providers:
                telemetry = inference_control.snapshot(service)
                providers['local']['capacity'] = {
                    'sampled_at': telemetry['sampled_at'],
                    **{key: telemetry['generation'][key] for key in ('running', 'queued', 'live_ewma_tps')},
                    'headroom_bytes': telemetry['memory']['headroom_bytes'],
                }
            return web.json_response(providers)
        if parts == ['backends', 'discover'] and request.method == 'POST':
            from . import discovery
            resources = await asyncio.to_thread(inference_control.resource_snapshot, service)
            summary = await asyncio.to_thread(discovery.merge_discovered, service['config'], resources)
            for backend in service['config']['backends'].values():
                model.validate(backend)
            store.atomic_json(service['root'] / 'controller.json', {'url': service['url'], 'config': service['config']})
            return web.json_response(summary)
        if parts == ['models'] and request.method == 'GET':
            from . import discovery
            return web.json_response({
                'disk_models': await asyncio.to_thread(discovery.discover_disk_models, service['config'].get('model_directories')),
                'backends': sorted(service['config']['backends'].keys()),
                'default_backend': service['config'].get('default_backend'),
            })
        if parts == ['default-model'] and request.method == 'POST':
            selected = body.get('backend')
            if not isinstance(selected, str) or selected not in service['config']['backends']:
                raise ValueError('unknown backend: ' + str(selected))
            previous = service['config'].get('default_backend')
            service['config']['default_backend'] = selected
            with store.transaction(service['root']) as db:
                store.put(db, 'settings', 'default_backend', {'backend': selected, 'previous': previous})
                store.emit(db, 'controller', 'default_model.updated', {'backend': selected, 'previous': previous})
            return web.json_response({'default_backend': selected, 'previous': previous})
        if parts == ['memory-guard'] and request.method == 'GET':
            from . import memory_guard
            reserve = int(service['config'].get('reserve_bytes', 12_000_000_000))
            mem = memory_guard.read_meminfo()
            plan = memory_guard.evaluate_pressure(mem['mem_available_bytes'], reserve)
            return web.json_response({**mem, **plan})
        if parts == ['expiry', 'wipe'] and request.method == 'POST':
            ids = body['ids']
            if not isinstance(ids, list) or any(not isinstance(i, str) or not i or
                    Path(i).name != i or i in ('.', '..') for i in ids):
                raise ValueError('invalid execution ids')
            ids = sorted(set(ids))
            async with contextlib.AsyncExitStack() as locks:
                for ident in ids:
                    await locks.enter_async_context(service.setdefault('control_locks', {}).setdefault(
                        ident, asyncio.Lock()))
                    with contextlib.closing(store.reader(service['root'])) as db:
                        exists = store.get(db, 'instances', ident) is not None
                    if exists:
                        await _control(service, ident, 'delete', silent=True)
                ready = await asyncio.to_thread(retention.purge, service['root'], ids, wipe=True)
                for ident in ready:
                    service.get('paused_owners', set()).discard(ident)
                    if service.get('activity'):
                        service['activity'].forget(ident)
                    if service.get('throughput'):
                        service['throughput'].set_phase(ident, None)
                    for key in ('children', 'retire_backoff'):
                        service.get(key, {}).pop(ident, None)
            return web.json_response({'done': len(ready) == len(ids), 'pending': sorted(set(ids)-set(ready))})
        if parts == ['expiry','retired'] and request.method == 'POST':
            ids = sorted(set(body['ids']))
            async with contextlib.AsyncExitStack() as locks:
                for ident in ids:
                    lock = service.setdefault('control_locks', {}).setdefault(ident, asyncio.Lock())
                    await locks.enter_async_context(lock)
                ready = await asyncio.to_thread(retention.purge, service['root'], ids,
                                                retired_before=time.time() - 14 * 86400)
            return web.json_response(ready)
        if parts in (['expiry','recent'], ['expiry','purge']) and request.method == 'POST':
            ids = body['ids']
            recent = await asyncio.to_thread(retention.recent, service['root'], ids, body.get('cutoff',0))
            if parts[1] == 'recent':
                return web.json_response(recent)
            with contextlib.closing(store.reader(service['root'])) as db:
                for ident in ids:
                    lock = service.setdefault('control_locks',{}).setdefault(ident,asyncio.Lock())
                    async with lock:
                        row = db.execute("""SELECT json_extract(body,'$.state'),json_extract(body,'$.pid'),
                            json_extract(body,'$.process_started') FROM records
                            WHERE kind='instances' AND id=?""", (ident,)).fetchone()
                        # Terminal records often retain the worker PID long after exit.
                        child = service.get('children', {}).get(ident)
                        if row and (row[0] not in ('complete','stopped','deleted','exhausted')
                                    or process_alive(row[1],row[2]) or (child and child.poll() is None)):
                            await _control(service,ident,'delete',silent=True)
            ready = await asyncio.to_thread(retention.purge,service['root'],ids)
            for ident in ready:
                service.get('paused_owners',set()).discard(ident)
                for key in ('children','retire_backoff','control_locks'):
                    service.get(key,{}).pop(ident,None)
            return web.json_response({'done':len(ready)==len(ids),'pending':sorted(set(ids)-set(ready))})
        if parts == ['local-agents', 'prefill-alarm'] and request.method == 'GET':
            return web.json_response(dict(service.get('slow_prefill_ema') or {'latched': False}))
        if parts == ['local-agents', 'prefill-alarm', 'reset'] and request.method == 'POST':
            state = service.setdefault('slow_prefill_ema', {})
            return web.json_response({'ok': True, 'slow_prefill_ema': local_agents.reset_slow_prefill_ema(state)})
        if parts == ['execution-summaries'] and request.method == 'POST':
            from . import execution_status
            ids = body.get('ids')
            if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids):
                raise ValueError('expected a list of execution IDs')
            with contextlib.closing(store.reader(service['root'])) as db:
                live = None
                if body.get('live'):
                    meter = service.get('throughput')
                    owner, phase = meter.active_phase() if meter else (None, None)

                    def live(instance):
                        local = _local_backend_location(service, instance) == 'local'
                        eng = phase if local and owner == instance['id'] else None
                        out = {'benched': local and instance.get('local_admission') == 'benched',
                               'engine_phase': eng}
                        if eng == 'prefill' and meter is not None:
                            prog = meter.prefill_progress(owner)
                            if prog:
                                out['prefill_position'] = prog['position']
                                out['prefill_total'] = prog['total']
                        return out

                return web.json_response(execution_status.summaries(db, ids, service.get('activity'), live=live))
        if parts == ['instances']:
            if request.method == 'POST':
                result = create(service, body)
            else:
                with contextlib.closing(store.reader(service['root'])) as db:
                    if request.query.get('summary') == '1':
                        result = [dict(row) for row in db.execute(
                            "SELECT id,json_extract(body,'$.state') AS state,json_extract(body,'$.session') AS session,"
                            "json_extract(body,'$.pid') AS pid FROM records WHERE kind='instances'")]
                    else:
                        result = store.all_records(db, 'instances')
            return web.json_response(result)
        if parts == ['events'] and request.query.get('follow')=='1':
            return await lifecycle_push.stream_events(request,service)
        if parts == ['events']:
            with contextlib.closing(store.reader(service['root'])) as db:
                return web.json_response(store.events(db, after=int(request.query.get('after', 0)), kind=request.query.get('kind')))
        if len(parts) >= 2 and parts[0] == 'instances':
            ident = parts[1]
            if len(parts) == 2:
                with contextlib.closing(store.reader(service['root'])) as db:
                    return web.json_response(store.require(db, 'instances', ident))
            if parts[2] == 'status' and request.method == 'GET':
                from . import execution_status
                with contextlib.closing(store.reader(service['root'])) as db:
                    try:
                        status = execution_status.snapshot(db,ident,request.query.get('authority'))
                    except KeyError as error:
                        raise web.HTTPNotFound(text='instance not found') from error
                tracker = service.get('activity')
                status['activity'] = tracker.get(ident, status['instance'].get('session')) if tracker else None
                status['last_activity_at'] = execution_status.live_last_activity_at(service, ident, status)
                return web.json_response(status)
            if parts[2] == 'control' and request.method == 'POST':
                if not isinstance(body.get('id'),str) or not body['id']:raise ValueError('control command requires a stable id')
                await control(service,ident,body['action'],body['id'],body.get('authority'),body.get('sequence'),body.get('result'),body.get('after_requests'))
                from . import execution_status
                with contextlib.closing(store.reader(service['root'])) as db:
                    return web.json_response({'command':body['id'],'status':execution_status.snapshot(db,ident)})
            if parts[2] in ('backend','binding') and request.method == 'POST':
                return web.json_response(rebind(service, ident, body))
            if parts[2] == 'configuration' and request.method == 'POST':
                return web.json_response(configure(service, ident, body))
            if parts[2] == 'inputs' and request.method == 'POST':
                return web.json_response(await submit_input_async(service, ident, body))
            if parts[2] == 'context' and request.method == 'GET':
                with contextlib.closing(store.reader(service['root'])) as db:
                    return web.json_response(store.get(db, 'contexts', ident))
            if parts[2] in ('transcript','session-export') and request.method == 'GET':
                live = parts[2] == 'transcript' and request.query.get('live') == '1'
                with contextlib.closing(store.reader(service['root'])) as db:
                    instance = store.require(db, 'instances', ident)
                    saved = store.get(db, 'transcripts', ident)
                password_file = service['root'] / 'instances' / ident / 'password'
                if instance.get('server_url') and password_file.exists() and instance['state'] not in ('exhausted','deleted'):
                    try:
                        from . import worker
                        if live:
                            messages = await asyncio.to_thread(worker.viewer_messages, instance['server_url'],
                                                               password_file.read_text(), instance['session'])
                            return web.json_response({'format': 'opencode.projected.v1', 'data': {'messages': messages}})
                        data = await asyncio.to_thread(worker.native, instance['server_url'], password_file.read_text(),
                            'experimental/session/' + instance['session'] + '/export', timeout=3)
                        return web.json_response({'format': 'opencode.projected.v1', 'data': data['data']})
                    except Exception:
                        if instance['state'] not in ('stopped','complete'):
                            raise web.HTTPServiceUnavailable(text='live transcript unavailable; saved snapshot may be stale')
                if not privacy.diagnostics(instance) and instance['state'] in ('exhausted','stopped','complete','failed'):
                    from . import worker
                    data = await asyncio.to_thread(worker.export_retained, service['root'], instance,
                                                   service['config'], service['url'], instance_token(service, ident), live=live)
                    return web.json_response(data)
                if saved:
                    return web.json_response(saved)
                transcript_file = service['root'] / 'instances' / ident / 'transcript.json'
                if transcript_file.exists():
                    return web.json_response(json.loads(transcript_file.read_text()))
                if instance['state'] in ('exhausted','stopped','complete','failed') and instance.get('session'):
                    try:
                        from . import worker
                        data = await asyncio.to_thread(
                            worker.export_retained, service['root'], instance,
                            service['config'], service['url'], instance_token(service, ident),
                        )
                        if privacy.diagnostics(instance):
                            store.atomic_json(transcript_file, data)
                            with store.transaction(service['root']) as db:
                                store.put(db, 'transcripts', ident, data)
                        return web.json_response(data)
                    except Exception:
                        pass
                return web.json_response({'error': 'transcript not available'}, status=404)
            if parts[2] == 'events':
                after = int(request.query.get('after', request.headers.get('Last-Event-ID', 0)))
                if request.query.get('follow') == '1':
                    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache'})
                    await response.prepare(request)
                    watcher = lifecycle_push.get_watcher(service)
                    dirty = watcher.subscribe()
                    try:
                        while not service['closing'] and request.transport is not None and not request.transport.is_closing():
                            dirty.clear()
                            with contextlib.closing(store.reader(service['root'])) as db:
                                events = store.events(db, ident, after)
                            for event in events:
                                await response.write(('id: ' + str(event['seq']) + '\ndata: ' + json.dumps(event) + '\n\n').encode())
                                after = event['seq']
                            while not dirty.is_set() and not service['closing'] and not watcher.closed:
                                try:
                                    await asyncio.wait_for(dirty.wait(), timeout=15.0)
                                except asyncio.TimeoutError:
                                    if request.transport is None or request.transport.is_closing():
                                        return response
                                    await response.write(b': keepalive\n\n')
                    except (ConnectionError, asyncio.CancelledError):
                        pass
                    finally:
                        watcher.unsubscribe(dirty)
                    return response
                with contextlib.closing(store.reader(service['root'])) as db:
                    return web.json_response(store.events(db, ident, after))
            if parts[2] == 'requests' and request.method == 'GET':
                with contextlib.closing(store.reader(service['root'])) as db:
                    return web.json_response(store.instance_requests(db, ident))
            if request.method == 'POST' and parts[2] in ('wait', 'complete', 'finish'):
                return web.json_response(await control(service, ident, 'complete' if parts[2] == 'finish' else parts[2], body.get('id'), result=body.get('result'), after_requests=body.get('after_requests')))
            if request.method == 'POST' and parts[2] in ('pause', 'resume', 'stop', 'delete'):
                return web.json_response(await control(service, ident, parts[2]))
        raise web.HTTPNotFound()
    except (ValueError, KeyError, TypeError) as error:
        return web.json_response({'error': str(error)}, status=400)


THROUGHPUT_PUSH_INTERVAL = 0.1
THROUGHPUT_KEEPALIVE_SECONDS = 15.0


async def throughput_stream(service, request):
    """Push decode-throughput accumulators and activity wakes as server-sent events.

    Rate updates coalesce for THROUGHPUT_PUSH_INTERVAL. Phase changes wake
    the stream immediately. Content-free activity changes arrive as named
    ``activity`` events. An idle stream carries only comment keepalives,
    because consumers decay the last state themselves.
    """
    meter = service['throughput']
    response = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store'})
    await response.prepare(request)
    listener = meter.listen()
    _, changed, phase_changed = listener
    tracker = service.get('activity')
    activity_changed = tracker.subscribe() if tracker is not None and hasattr(tracker, 'subscribe') else None
    write_lock = asyncio.Lock()

    async def send(chunk):
        async with write_lock:
            await response.write(chunk)

    async def push_activity():
        try:
            while not service.get('closing'):
                await activity_changed.wait()
                await asyncio.sleep(0.25)
                activity_changed.clear()
                if service.get('closing'):
                    return
                await send(b'event: activity\ndata: {}\n\n')
        except (ConnectionError, asyncio.CancelledError):
            pass

    activity_task = asyncio.create_task(push_activity()) if activity_changed is not None else None
    def _is_live(state):
        return (state.get('decoding') or state.get('prefilling')
                or (state.get('decode_tps') or 0.0) >= 0.05
                or (state.get('prefill_tps') or 0.0) >= 0.05)

    try:
        cur = meter.state()
        await send(('data: ' + json.dumps(cur) + '\n\n').encode())
        tail_active = _is_live(cur)
        while not service.get('closing'):
            wait_s = THROUGHPUT_PUSH_INTERVAL if tail_active else THROUGHPUT_KEEPALIVE_SECONDS
            try:
                await asyncio.wait_for(changed.wait(), wait_s)
            except asyncio.TimeoutError:
                if not tail_active:
                    await send(b': keepalive\n\n')
                    continue
            changed.clear()
            phase_changed.clear()
            cur = meter.state()
            tail_active = _is_live(cur)
            if not tail_active:
                cur = {**cur, 'decode_tps': 0.0, 'prefill_tps': 0.0}
            await send(('data: ' + json.dumps(cur) + '\n\n').encode())
            if tail_active:
                try:
                    await asyncio.wait_for(phase_changed.wait(), THROUGHPUT_PUSH_INTERVAL)
                except asyncio.TimeoutError:
                    pass
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        if activity_task is not None:
            activity_task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await activity_task
            tracker.unsubscribe(activity_changed)
        meter.unlisten(listener)
    return response


def watch_client(service, instance):
    """Delete an external binding the moment its client process exits (pidfd readiness)."""
    pid = instance.get('client_pid')
    if not pid or instance.get('state') == 'deleted' or not hasattr(os, 'pidfd_open'):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    watchers = service.setdefault('client_watchers', {})
    ident = instance['id']
    if ident in watchers and watchers[ident][0] == pid:
        return
    try:
        fd = os.pidfd_open(pid, 0)
    except ProcessLookupError:
        return  # already gone: the maintenance pass deletes it
    if not process_alive(pid, instance.get('client_started')):
        os.close(fd)
        return  # pid reused by another process: the maintenance pass deletes it
    watchers[ident] = (pid, fd)

    def exited():
        loop.remove_reader(fd)
        os.close(fd)
        if watchers.get(ident) == (pid, fd):
            watchers.pop(ident, None)
        if not service['closing']:
            asyncio.create_task(_delete_dead_client(service, ident, pid))
    loop.add_reader(fd, exited)


async def _delete_dead_client(service, ident, pid):
    with contextlib.closing(store.reader(service['root'])) as db:
        current = store.get(db, 'instances', ident)
    if current and current.get('driver') == 'external' and current.get('client_pid') == pid and current['state'] != 'deleted':
        await control(service, ident, 'delete')


def watch_worker(service,ident,pid):
    """Kernel exit readiness wakes the one durable death reconciler immediately."""
    if not hasattr(os,'pidfd_open'):return
    watchers=service.setdefault('worker_watchers',{})
    old=watchers.get(ident)
    if old and old[0]==pid:return
    loop=asyncio.get_running_loop()
    if old:
        loop.remove_reader(old[1]);os.close(old[1])
    try:fd=os.pidfd_open(pid,0)
    except ProcessLookupError:
        asyncio.create_task(reconcile_death(service,ident,pid));return
    watchers[ident]=(pid,fd)
    def died():
        loop.remove_reader(fd);os.close(fd)
        if watchers.get(ident)==(pid,fd):watchers.pop(ident,None)
        if not service['closing']:asyncio.create_task(reconcile_death(service,ident,pid))
    loop.add_reader(fd,died)


async def reconcile_death(service,ident,pid):
    child=service.setdefault('children',{}).get(ident)
    if child and child.pid==pid:child.poll()
    with store.transaction(service['root']) as db:
        current=store.require(db,'instances',ident)
        if current['state'] in ('stopped','deleted','exhausted','complete') or current.get('exhausted'):return
        owns=current.get('pid')==pid or (child and child.pid==pid)
        if not owns:return
        stopped=current.get('stopped_workers')
        if isinstance(stopped,dict) and str(pid) in stopped and stopped[str(pid)]==current.get('process_started'):
            return
        dead=[pid,current.get('process_started')]
        if current.get('last_dead_worker')!=dead:
            current['last_dead_worker']=dead;current.pop('active_request',None)
            for request in store.instance_requests(db,ident,states=('running',)):
                if request['instance']==ident and request['state']=='running':
                    request.update(state='interrupted',recovery=True);store.put(db,'requests',request['id'],request)
                    store.emit(db,ident,'request.interrupted',{'id':request['id'],'reason':'worker-exit'})
            failures=(current.get('worker_recovery') or {}).get('failures',0)+1
            delay=_retry_delay(service['config'],failures-1) if failures>1 else 0.0
            worker_recovery.failed(db,current,service['config'],component='worker',delay=delay)
            store.put(db,'instances',ident,current)
            store.emit(db,ident,'daemon.died',{'pid':pid,'session':current['session']})
    ensure_worker(service,current)



async def maintain(service):
    wake = service.setdefault('maintain_wake', asyncio.Event())
    while not service['closing']:
        wake.clear()
        next_deadline = None
        now_mono = time.monotonic()
        now_wall = time.time()
        try:
            with contextlib.closing(store.reader(service['root'])) as db:
                instances = store.active_instance_metadata(db)
            for instance in instances:
                try:
                    if instance.get('driver')=='external' and instance.get('client_pid') and instance['state']!='deleted':
                        same_boot=instance['client_boot']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                        if not same_boot or not process_alive(instance['client_pid'],instance['client_started']):
                            await control(service,instance['id'],'delete')
                            continue
                    if is_terminal_metadata(instance):
                        if instance.get('retire_pending'):
                            _schedule_retire(service, instance['id'], instance.get('retire_pending'))
                        continue
                    if instance.get('pid') and not process_alive(instance['pid'], instance.get('process_started')):
                        await reconcile_death(service, instance['id'], instance['pid'])
                    else:
                        child = service.get('children', {}).get(instance['id'])
                        if child is not None and child.poll() is not None and instance.get('pid') != child.pid:
                            await reconcile_death(service, instance['id'], child.pid)
                    await reconcile_backend(service, instance)
                    if instance.get('retire_pending'):
                        _schedule_retire(service, instance['id'], instance.get('retire_pending'))
                    # Only a possible launch or recovery needs an authoritative reread.
                    if (instance.get('driver') != 'external' and not instance.get('worker_recovery')
                            and process_alive(instance.get('pid'), instance.get('process_started'))):
                        watch_worker(service, instance['id'], instance['pid'])
                    else:
                        ensure_worker(service, instance)
                    recovery_retry = (instance.get('worker_recovery') or {}).get('retry_at')
                    if isinstance(recovery_retry, (int, float)) and recovery_retry > now_wall:
                        delta = recovery_retry - now_wall
                        next_deadline = delta if next_deadline is None else min(next_deadline, delta)
                except Exception as error:
                    service['last_maintain_error'] = str(error)
            for entry in (service.get('retire_backoff') or {}).values():
                backoff_until = entry.get('retry_at') if isinstance(entry, dict) else entry
                if isinstance(backoff_until, (int, float)):
                    delta = max(0.05, backoff_until - now_mono)
                    next_deadline = delta if next_deadline is None else min(next_deadline, delta)
            try:
                await store.background(
                    retention.maintain,
                    service['root'],
                    state=service.setdefault('retention_state', {}),
                )
            except Exception as error:
                service['last_retention_error'] = str(error)
        except Exception as error:
            service['last_maintain_error'] = str(error)
        snapshot_retry = cache_snapshots.schedule_pending(service)
        if snapshot_retry is not None:
            next_deadline = snapshot_retry if next_deadline is None else min(next_deadline, snapshot_retry)
        base_interval = float(service['config'].get('maintain_seconds', 30.0))
        timeout = base_interval if next_deadline is None else max(0.05, min(base_interval, next_deadline))
        try:
            await asyncio.wait_for(wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass


def backend_signature(backend):
    return store.digest({key: backend.get(key) for key in ('mode', 'location', 'url', 'model', 'socket', 'identity', 'adapter', 'namespace')})


def is_terminal_metadata(instance):
    """Dormant instances do not need a backend refresh or a configuration alert.

    A stopped/complete instance is not running inference, so a removed backend
    is not an active fault and must not raise a recovery alert. Resume and the
    maintain loop reconcile the backend again once the instance is active.
    """
    return instance.get('state') in ('stopped', 'deleted', 'exhausted', 'complete') or bool(instance.get('exhausted'))


def backend_error(service, instance):
    backend = service['config']['backends'].get(instance['backend'])
    if backend is None:
        return 'configured backend is unavailable'
    err = station_backend_error(instance['station'], instance['backend'], backend)
    if err:
        return err
    if backend['location'] != 'local':
        if not instance.get('compaction', True):
            return 'hosted backend requires compaction'


def _prepare_backend_refresh(service, ident, instance=None):
    if instance is None:
        with contextlib.closing(store.reader(service['root'])) as db:
            instance = store.require_instance_metadata(db, ident)
    if is_terminal_metadata(instance):
        return
    backend = service['config']['backends'].get(instance['backend'])
    if (not instance.get('configuration_error') and not backend_error(service, instance)
            and instance.get('backend_signature') == backend_signature(backend)):
        return
    with store.transaction(service['root']) as db:
        instance = store.require(db, 'instances', ident)
        if is_terminal_metadata(instance):
            return
        fault = backend_error(service, instance)
        backend = service['config']['backends'].get(instance['backend'])
        changed = backend is not None and instance.get('backend_signature') != backend_signature(backend)
        if not fault and not changed and not instance.get('configuration_error'):
            return
        reason = fault or 'backend configuration is being refreshed'
        if instance.get('configuration_error') != reason:
            instance['configuration_error'] = reason
            store.put(db, 'instances', ident, instance)
            # A compatible backend edit only gates new inference until the old
            # runner is reaped; it is not a configuration fault. Emitting
            # instance.configuration_error here made every live instance look
            # like a recovery failure during a planned backend or model change.
            store.emit(db, ident,
                       'instance.configuration_error' if fault else 'instance.configuration_refresh',
                       {'error': reason})
    return instance,fault,backend,changed


def _finish_backend_refresh(service, ident, changed, fault, backend):
    with store.transaction(service['root']) as db:
        current = store.require(db, 'instances', ident)
        if changed and not fault:
            current['generation'] = current.get('generation', 0) + 1
            current['backend_signature'] = backend_signature(backend)
            current.pop('retire_pending', None)
            service.get('retire_backoff', {}).pop(ident, None)
        if not fault:
            current.pop('configuration_error', None)
        current.pop('active_request', None)
        for request in store.instance_requests(db, ident, states=('running',)):
            if request['instance'] == ident and request['state'] == 'running':
                request.update(state='interrupted', recovery=True)
                store.put(db, 'requests', request['id'], request)
                store.emit(db, ident, 'request.interrupted', {'id': request['id'], 'reason': 'backend-configuration'})
        store.put(db, 'instances', ident, current)
        if not fault:
            store.emit(db, ident, 'instance.configuration_restored', {'backend': current['backend']})


async def reconcile_backend(service, instance):
    """Reconcile backend policy without blocking the controller on SQLite writers."""
    ident=instance['id']
    prepared=await asyncio.to_thread(_prepare_backend_refresh,service,ident,instance)
    if prepared is None:return
    instance,fault,backend,changed=prepared
    # Gate new inference before retiring a runner configured for the old backend.
    from . import worker
    await asyncio.to_thread(worker._reconcile_credentials, service['root'], ident)
    child = service['children'].get(ident)
    registered = process_alive(instance.get('pid'), instance.get('process_started'))
    pid = instance.get('pid') if registered else child.pid if child and child.poll() is None else None
    if pid:
        await asyncio.to_thread(processes.stop,pid,process=child,group=True)
    await asyncio.to_thread(_finish_backend_refresh,service,ident,changed,fault,backend)


def migrate_local_only(root):
    """Strip legacy local_only from stored runtime instances, converting local_only=True to allowed_providers=['local']."""
    with store.transaction(root) as db:
        for row in store.instance_metadata(db):
            st = row.get('station')
            if isinstance(st, dict) and 'local_only' in st:
                row = store.require(db, 'instances', row['id'])
                row['station'] = normalize_station_providers(st)
                store.put(db, 'instances', row['id'], row)


def migrate_priority_field(root):
    """One-time migration of persisted instance weight -> priority."""
    with store.transaction(root) as db:
        for instance in store.all_records(db, 'instances'):
            changed = False
            if 'weight' in instance:
                old_weight = instance.pop('weight')
                if isinstance(old_weight, (int, float)) and not isinstance(old_weight, bool) and math.isfinite(old_weight) and old_weight > 0:
                    instance['priority'] = old_weight
                changed = True
            prio = instance.get('priority')
            if prio is not None and (isinstance(prio, bool) or not isinstance(prio, (int, float)) or not math.isfinite(prio) or prio <= 0):
                instance['priority'] = 1
                changed = True
            if changed:
                store.put(db, 'instances', instance['id'], instance)


def _base_scheduling_priority(service, instance):
    priority = instance.get('priority', 1)
    if instance.get('driver') == 'external' and 'external_client_priority' in service['config']:
        priority = service['config']['external_client_priority']
    return priority


def scheduling_tier(service, instance):
    """Lottery priority for one request; configured external_client_priority overrides clients' own.

    The instance's pending event priority is a separate tier above ordinary
    standing priorities: critical events receive a dominant share until their
    input finishes, while priorities inside one tier stay proportional.
    """
    base = _base_scheduling_priority(service, instance)
    level = local_agents.normalize_event_priority(instance.get('local_event_priority'))
    return {'priority': local_agents.effective_priority(base, level),
            'base_priority': base, 'event_priority': level}


def _local_agents_wait_timeout(service, status):
    """Compute the next time-based deadline for local_agents_loop, or None when idle."""
    now = time.time()
    deadlines = []
    if status.get('overloaded'):
        until = (service.get('local_agents_overload') or {}).get('until')
        if isinstance(until, (int, float)) and not isinstance(until, bool) and until > now:
            deadlines.append(max(0.05, until - now))
        else:
            deadlines.append(1.0)
    if status.get('benched', 0) > 0:
        dwell_at = status.get('next_dwell_at')
        if isinstance(dwell_at, (int, float)) and not isinstance(dwell_at, bool) and dwell_at > now:
            deadlines.append(max(0.05, dwell_at - now))
        for key in ('next_overdue_at', 'next_protected_at'):
            deadline = status.get(key)
            if isinstance(deadline, (int, float)) and not isinstance(deadline, bool) and deadline > now:
                deadlines.append(max(0.05, deadline - now))
        aging = float((service.get('config') or {}).get('local_agent_aging_seconds', local_agents.DEFAULT_AGING_SECONDS))
        deadlines.append(min(5.0, max(0.5, aging / 20.0)))
    return min(deadlines) if deadlines else None


async def local_agents_loop(service):
    """Reconcile local-agent seats on wakes, SQLite commits, and bounded deadlines."""
    wake = service.setdefault('local_agents_wake', asyncio.Event())
    watcher = lifecycle_push.get_watcher(service)
    dirty = watcher.subscribe()
    read_db = store.reader(service['root'], check_same_thread=False)
    try:
        while not service.get('closing'):
            wake.clear()
            dirty.clear()
            try:
                status = await store.background(reconcile_local_agents, service, read_db=read_db)
            except Exception as error:
                service['last_local_agent_error'] = str(error)
                status = {}
            if service.get('closing'):
                break
            timeout = _local_agents_wait_timeout(service, status)
            await _wait_pool_signal(wake, dirty, timeout=timeout)
    finally:
        read_db.close()
        watcher.unsubscribe(dirty)


def application(root, config, url):
    root = store.initialize(root)
    _reconcile_stale_inference_states(root)
    migrate_local_only(root)
    migrate_priority_field(root)
    config = {'poll_seconds': 0.1, 'slice_seconds': 1.0, 'max_concurrent_local': 4, **config}
    limit = config.get('worker_crash_limit', 3)
    if type(limit) is not int or limit < 1:
        raise ValueError('worker_crash_limit must be a positive integer')
    stable = config.get('worker_stable_seconds', 60.0)
    if type(stable) not in (int, float) or not math.isfinite(stable) or stable <= 0:
        raise ValueError('worker_stable_seconds must be finite and positive')
    if 'external_client_weight' in config:
        raise ValueError('external_client_weight is no longer supported; use external_client_priority')
    if 'external_client_priority' in config:
        scheduler.validate(config['external_client_priority'])
    from cointos_router.policy import REMOVED_PROVIDERS, backend_provider
    config['backends'] = {name: info for name, info in config['backends'].items()
                          if backend_provider(name, info) not in REMOVED_PROVIDERS}
    if config.get('opencode_discovery'):
        from . import discovery
        discovery.merge_discovered(
            config, resources=discovery.configured_resources(config.get('backends', {})))
    for name, backend in config['backends'].items():
        model.validate(backend)
        if backend['mode'] == 'step':
            backend.setdefault('namespace', 'cointos-scheduler-' + store.digest(str(root))[:16])
            backend.setdefault('cache_directory', str(root / 'cache' / name))
    backend_profiles.resolve(config)
    snapshots = snapshot_manager.SnapshotManager(
        root / 'snapshots' / 'ram',
        root / 'snapshots' / 'disk',
        budget_bytes=int(config.get('snapshot_ram_budget_bytes', 256 * 1024 * 1024)),
    )
    service = {'root': root, 'config': config, 'url': url, 'token': token(root), 'pools': {}, 'admission_pools': {}, 'snapshot_manager': snapshots, 'pool_tasks': [], 'children': {}, 'inflight': {}, 'inference_tasks': set(), 'backend_locks': {}, 'retire_tasks': {}, 'retire_backoff': {}, 'request_backoff': {}, 'closing': False, 'input_notices': set(),
               'local_agents_samples': [], 'local_agents_status': {},
               'throughput': throughput.Meter(config.get('throughput_tau_seconds', throughput.DEFAULT_TAU_SECONDS))}
    with contextlib.closing(store.reader(root)) as db:
        settings=store.get(db,'settings',backend_profiles.settings_key(config))
    if settings:inference_control.apply(service,settings,persist=False,reconcile=False)
    with contextlib.closing(store.reader(root)) as db:
        service['input_notices'] = {
            row[0] for row in db.execute(
                "SELECT DISTINCT json_extract(body,'$.instance') FROM records "
                "WHERE kind='requests' AND json_extract(body,'$.mode')='inject' "
                "AND json_extract(body,'$.state') IN ('queued','running')"
            ) if row[0]
        }
    service['background'] = background.Background(service, bounded_scope)
    app = web.Application(client_max_size=0)
    app['service'] = service
    app.router.add_route('*', '/{tail:.*}', handle)
    async def startup(app):
        owner = (root / 'controller.lock').open('a')
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            owner.close()
            raise RuntimeError('another controller owns this state root') from None
        service['owner_lock'] = owner
        await service['background'].recover()
        service['injection_reader'] = store.reader(root)
        with store.transaction(root) as db:
            store.configure_stream_log(db, config.get('stream_log', True))
        store.atomic_json(root / 'controller.json', {'url': url, 'config': config})
        # A controller restart never invents a successful receipt for an in-flight hosted request.
        with store.transaction(root) as db:
            for record in store.inference_by_state(db, 'running'):
                record['state'] = 'uncertain'
                store.put(db, 'inference', record['id'], record)
        with contextlib.closing(store.reader(root)) as db:
            instances = store.instance_metadata(db)
        for instance in instances:
            await reconcile_backend(service, instance)
            if instance.get('retire_pending'):
                _schedule_retire(service, instance['id'], instance.get('retire_pending'))
        service['local_agents_wake'] = asyncio.Event()
        reconcile_local_agents(service)
        for instance in instances:
            ensure_worker(service, instance)
        with store.transaction(root) as db:
            for instance in instances:
                prior = store.get(db, 'idle_snapshots', instance['id'])
                if cache_snapshots.supported(service, instance) and cache_snapshots.eligible(db, instance) and (prior is None or not cache_snapshots.owns(instance, prior)):
                    cache_snapshots.request(db, instance, 'bootstrap:' + store.digest(cache_snapshots.binding(instance)))
        from . import native_events
        service['native_events'] = asyncio.create_task(native_events.follow(service))
        service['activity'] = activity.Tracker(root)
        service['activity_task'] = asyncio.create_task(service['activity'].run(service))
        service['maintenance'] = asyncio.create_task(maintain(service))
        service['local_agents_task'] = asyncio.create_task(local_agents_loop(service))
        service['background_task'] = asyncio.create_task(service['background'].run())
    async def cleanup(app):
        service['closing'] = True
        _notify_all_pools(service)
        _notify_maintain(service)
        _notify_local_agents(service)
        lifecycle_push.close_watcher(service)
        for pid,fd in service.get('worker_watchers',{}).values():
            asyncio.get_running_loop().remove_reader(fd);os.close(fd)
        service.get('worker_watchers',{}).clear()
        tasks = [service['maintenance'], service['native_events'], service['activity_task'], *service['pool_tasks'], *service.get('retire_tasks', {}).values(), *service.get('idle_snapshot_tasks', {}).values()]
        if service.get('local_agents_task') is not None:
            tasks.append(service['local_agents_task'])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Agent workers survive controller replacement; stop/delete is explicit.
        service['injection_reader'].close()
        service['owner_lock'].close()
    async def shutdown(app):
        service['closing'] = True
        service['background'].wake.set()
        await service['background_task']
        lifecycle_push.close_watcher(service)
        with store.transaction(root) as db:
            for record in store.inference_by_state(db, 'running'):
                record['state'] = 'uncertain'
                store.put(db, 'inference', record['id'], record)
        for task in service['inference_tasks']:
            task.cancel()
    app.on_startup.append(startup)
    app.on_shutdown.append(shutdown)
    app.on_cleanup.append(cleanup)
    return app
