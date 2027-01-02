"""One durable retry authority for worker and native-server crashes."""
import time
from . import store


def failed(db, instance, config, *, component, delay=0):
    recovery = instance.get('worker_recovery') or {}
    if recovery.get('blocked'):
        return True
    # Native execution can prove a healthy interval before reporting its next exit.
    if recovery.get('started_at') and time.time() >= recovery['stable_at']:
        recovery = {}
    failures = recovery.get('failures', 0) + 1
    limit = config.get('worker_crash_limit', 3)
    blocked = failures >= limit
    instance['worker_recovery'] = {'failures': failures, 'limit': limit, 'blocked': blocked,
        'retry_at': time.time() + delay}
    if blocked:
        if instance['state'] != 'paused':
            instance['state'] = 'failed'
        instance['last_error'] = 'worker crash loop; explicit resume required'
        store.emit(db, instance['id'], 'daemon.crash_loop', {'reason': 'worker_crash_loop',
            'component': component, 'failures': failures, 'limit': limit,
            'retrying': False, 'backend': instance['backend']})
    store.put(db, 'instances', instance['id'], instance)
    return blocked


def started(db, instance, config):
    recovery = instance.get('worker_recovery')
    if recovery and not recovery.get('blocked'):
        recovery['started_at'] = time.time()
        recovery['stable_at'] = time.time() + config.get('worker_stable_seconds', 60.0)
        store.put(db, 'instances', instance['id'], instance)


def healthy(db, instance):
    recovery = instance.get('worker_recovery') or {}
    if recovery and not recovery.get('blocked') and time.time() >= recovery.get('stable_at', float('inf')):
        instance.pop('worker_recovery', None)
        store.put(db, 'instances', instance['id'], instance)


def requeue_severed(db, instance, *, cause='scheduler_restart', reason='scheduler_restart'):
    """Return an instance's in-flight running requests to the recovery queue.

    Called when a scheduler/worker start severs an in-flight turn. Emits the
    durable ``request.requeued`` fact so observers can distinguish an automatic
    restart retry from a fresh job or an arbitrary failure.
    """
    ident = instance['id'] if isinstance(instance, dict) else instance
    requeued = []
    for request in store.instance_requests(db, ident, states=('running',)):
        if request.get('state') != 'running':
            continue
        request.update(state='interrupted', recovery=True)
        request.pop('completed_at', None)
        request.pop('retry_at', None)
        store.put(db, 'requests', request['id'], request)
        store.emit(db, ident, 'request.interrupted', {'id': request['id'], 'reason': 'worker-restart'})
        details = {
            'id': request['id'],
            'request': request['id'],
            'previous_request': request['id'],
            'previous_execution': ident,
            'execution': ident,
            'cause': cause,
            'reason': reason,
        }
        store.emit(db, ident, 'request.requeued', details)
        requeued.append(request['id'])
    return requeued
