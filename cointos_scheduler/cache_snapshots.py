"""Idle cache commands guarded by the scheduler's current execution records."""
import asyncio
import contextlib
import time

from . import control_socket, privacy, store


def instance_metadata(db, ident):
    rows = store.instance_metadata(db, ident)
    return rows[0] if rows else None


def eligible(db, instance):
    if instance is None:
        return False
    if instance.get('active_request') or instance.get('state') in ('stopped', 'deleted', 'complete', 'failed', 'exhausted'):
        return False
    if privacy.policy(instance.get('privacy'))['completed_turns'] == 'discard':
        return False
    return not db.execute(
        "SELECT 1 FROM records WHERE kind='requests' AND json_extract(body,'$.instance')=? "
        "AND json_extract(body,'$.state') IN ('queued','running','interrupted','failed') LIMIT 1",
        (instance['id'],),
    ).fetchone()


def binding(instance):
    return {key: instance.get(key) for key in ('generation', 'session', 'backend')}


def supported(service, instance):
    backend = service.get('config', {}).get('backends', {}).get(instance.get('backend'))
    return bool(backend and backend.get('snapshots') and backend.get('adapter') == 'cointos_scheduler.control_socket')


def request(db, instance, boundary):
    """A native idle observation accepts a cache command, never a new phase."""
    if privacy.policy(instance.get('privacy'))['completed_turns'] == 'discard':
        return
    previous = store.get(db, 'idle_snapshots', instance['id'])
    command = {'instance': instance['id'], **binding(instance), 'boundary': boundary, 'status': 'pending'}
    if previous and all(previous.get(key) == value for key, value in command.items() if key != 'status'):
        return
    if previous and owns(instance, previous):
        saved = previous.get('last_saved_at')
        if previous.get('status') == 'ready' and previous.get('captures'):
            saved = previous.get('captured_at')
        if saved is not None:
            command['last_saved_at'] = saved
    store.put(db, 'idle_snapshots', instance['id'], command)


def idle_delay(command, backend, now):
    saved = command.get('last_saved_at')
    if saved is None:
        return 0
    interval = backend.get('idle_snapshot_interval_seconds', 0)
    return max(0, min(interval, saved + interval - now))


def owns(instance, command):
    return instance is not None and binding(instance) == {key: command.get(key) for key in binding(instance)}


async def settle(function, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise


async def capture(service, ident):
    from .service import pool_name
    with contextlib.closing(store.reader(service['root'])) as db:
        command = store.get(db, 'idle_snapshots', ident)
    if not command or command.get('status') != 'pending':
        return
    backend = service['config']['backends'].get(command['backend'])
    if not backend or backend.get('adapter') != 'cointos_scheduler.control_socket' or not backend.get('snapshots'):
        return
    backend = {**backend, 'timeout': min(backend.get('timeout') or 20, 20)}
    pool = pool_name(backend, command['backend'])
    lock = service['backend_locks'].setdefault(pool, asyncio.Lock())
    async with lock:
        if backend.get('defer_idle_saves') and service.get('pools', {}).get(pool):
            return  # Pending command is retried when the pool drains.
        with contextlib.closing(store.reader(service['root'])) as db:
            current = instance_metadata(db, ident)
            latest = store.get(db, 'idle_snapshots', ident)
            if latest != command or not owns(current, command) or not eligible(db, current):
                return
        if idle_delay(command, backend, time.time()):
            return
        try:
            captures = await settle(control_socket.capture_residents, backend, ident, 'idle')
        except Exception as error:
            with store.transaction(service['root']) as db:
                if store.get(db, 'idle_snapshots', ident) == command:
                    attempts = int(command.get('attempts', 0)) + 1
                    command.update(error=str(error) if privacy.diagnostics(current) else 'native cache operation failed', attempts=attempts,
                                   status='failed' if attempts >= 3 else 'pending', retry_at=time.time() + min(2 ** (attempts - 1), 8))
                    store.put(db, 'idle_snapshots', ident, command)
                    store.emit(db, ident, 'cache.snapshot.failed', {'boundary': command['boundary'], 'error': command['error']})
            from .service import _notify_maintain
            _notify_maintain(service)
            return
        with store.transaction(service['root']) as db:
            current = instance_metadata(db, ident)
            latest = store.get(db, 'idle_snapshots', ident)
            saved_at = time.time()
            if latest == command and owns(current, command):
                command.update(status='ready', captures=captures, captured_at=saved_at)
                if captures:
                    command['last_saved_at'] = saved_at
                command.pop('error', None)
                command.pop('attempts', None)
                command.pop('retry_at', None)
                store.put(db, 'idle_snapshots', ident, command)
                store.emit(db, ident, 'cache.snapshot.ready', {'boundary': command['boundary'], 'captures': captures})

            elif (captures and latest and latest.get('status') == 'pending'
                  and owns(current, command) and owns(current, latest)):
                # A newer turn arrived during native I/O. Keep its boundary pending.
                latest['last_saved_at'] = saved_at
                store.put(db, 'idle_snapshots', ident, latest)


def schedule_pending(service):
    from .service import pool_name
    if not any(b.get('snapshots') and b.get('adapter') == 'cointos_scheduler.control_socket'
               for b in service['config']['backends'].values()):
        return None
    tasks = service.setdefault('idle_snapshot_tasks', {})
    now = time.time()
    retry_delay = None
    with contextlib.closing(store.reader(service['root'])) as db:
        pending = [item for item in store.all_records(db, 'idle_snapshots')
                   if item.get('status') == 'pending']
        ready = []
        for item in pending:
            current = instance_metadata(db, item['instance'])
            backend = service['config']['backends'].get(item.get('backend'))
            if (backend and backend.get('snapshots') and backend.get('adapter') == 'cointos_scheduler.control_socket'
                    and owns(current, item) and eligible(db, current)):
                if backend.get('defer_idle_saves') and service.get('pools', {}).get(pool_name(backend, item['backend'])):
                    continue
                delay = max(idle_delay(item, backend, now), item.get('retry_at', 0) - now)
                if delay:
                    retry_delay = delay if retry_delay is None else min(delay, retry_delay)
                else:
                    ready.append(item)
    for command in ready:
        ident = command['instance']
        if ident not in tasks or tasks[ident].done():
            tasks[ident] = asyncio.create_task(capture(service, ident))
            # A newer boundary may supersede this command while native I/O runs.
            # Wake maintenance only after this task becomes replaceable.
            from .service import _notify_maintain
            tasks[ident].add_done_callback(lambda task: _notify_maintain(service))
    return retry_delay


async def capture_interrupted(service, job, pool):
    """Preserve the actual native boundary before an interrupted job leaves its pool."""
    backend = job['backend']
    if not backend.get('snapshots') or backend.get('adapter') != 'cointos_scheduler.control_socket':
        return
    lock = service['backend_locks'].setdefault(pool, asyncio.Lock())
    try:
        async with lock:
            captures = await settle(control_socket.capture_residents, {**backend, 'timeout': min(backend.get('timeout') or 20, 20)},
                                   job.get('client', job['owner']), 'interrupted')
        with store.transaction(service['root']) as db:
            store.emit(db, job['owner'], 'cache.snapshot.interrupted', {'captures': captures})
    except Exception as error:
        with store.transaction(service['root']) as db:
            current = instance_metadata(db, job['owner'])
            store.emit(db, job['owner'], 'cache.snapshot.failed', {'error': str(error) if current and privacy.diagnostics(current) else 'native cache operation failed', 'boundary': 'interrupted'})


async def release_idle_resident(service, backend, active_owner, pool):
    """The dispatch pool reclaims a snapshotted idle owner under its native lock."""
    from .service import pool_name
    executing = {job['owner'] for job in service.get('pools', {}).get(pool, {}).values() if not job['future'].done() and not job.get('paused')}
    with contextlib.closing(store.reader(service['root'])) as db:
        choices = []
        for command in store.all_records(db, 'idle_snapshots'):
            current = instance_metadata(db, command['instance'])
            candidate = service['config']['backends'].get(command.get('backend'))
            if (command.get('status') == 'ready' and command['instance'] != active_owner and command['instance'] not in executing
                    and candidate and pool_name(candidate, command['backend']) == pool
                    and owns(current, command) and eligible(db, current)):
                choices.append(command)
    for command in sorted(choices, key=lambda item: item['captured_at']):
        resident = await settle(control_socket.call, backend, 'residents')
        owners = [item['owner'] for item in command['captures'] if item['owner'] in resident.get('owners', [])]
        if owners:
            await settle(control_socket.call, backend, 'release_residents', owners=owners)
            with store.transaction(service['root']) as db:
                store.emit(db, command['instance'], 'cache.resident.released', {'owners': owners, 'reason': 'admission-headroom'})
            return True
    return False


async def release_inactive_resident(service, backend, protected, owner):
    result = await settle(control_socket.reclaim_inactive, backend, protected)
    if result:
        with store.transaction(service['root']) as db:
            store.emit(db, owner, 'cache.resident.released', {**result, 'reason': 'admission-headroom'})
    return bool(result)
