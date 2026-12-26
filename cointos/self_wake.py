"""Optional service event source. Execution and context phases belong to their existing owners."""
import asyncio
import contextlib
import os
import random
import sys
import time

from . import context_control, execution, storage as dbs, telemetry

STREAM = 'system.self_wake'
PROMPT = ('Quiet self-check. Notify the user only about a real problem or noteworthy result. '
          'Look around for issues and useful opportunities within your remit. Act quietly, '
          'including launching worthwhile multi-hour work. Prefer local ephemera to use spare GPU '
          'capacity and save hosted tokens. If nothing merits action, finish silently.')


def probability(hour, local, gpu, load, queued, running, idle):
    """Per-minute chance; idle is seconds since the most recent turn or creation."""
    night = hour >= 23 or hour < 7
    rate = (4 if local and night else 1 if night else 0.5) / 60
    quiet = max(0, min(1, (idle - 600) / 1200))
    spare = max(0, 1 - load) * max(0, 1 - gpu / 100)
    return rate * quiet * spare / (1 + 4 * queued + 2 * running)


def eligible(identity):
    return (identity and identity.get('state') == 'active' and identity.get('admission') != 'creating'
            and (identity.get('definition') or {}).get('self_wake') is True)


def publish_if_current(db, identity, slot, publish_tx):
    ident, owner = identity['id'], identity['instance']
    current = dbs.get(db, 'identities', ident)
    if not eligible(current) or current['instance'] != owner or current.get('backend') != identity.get('backend'):
        return
    if (dbs.get(db, 'imports', ident) or {}).get('state') == 'staged':
        return
    if context_control.current(db, current, owner)['state'] in context_control.HELD:
        return
    if db.execute("SELECT 1 FROM deliveries WHERE target=? AND status IN ('pending','admitting') LIMIT 1",
                  (ident,)).fetchone():
        return
    key = 'self-wake.' + ident
    if not dbs.get(db, 'streams', STREAM):
        dbs.put(db, 'streams', STREAM, {'id': STREAM, 'system': True, 'truncate': False, 'recipient_field': 'payload.identity'})
    subscription = dbs.get(db, 'subscriptions', key)
    if subscription and not subscription.get('enabled', True):
        return
    if not subscription:
        dbs.put(db, 'subscriptions', key, {'id': key, 'stream': STREAM, 'type': 'self.wake',
                'target': ident, 'delivery_mode': 'queue',
                'equals': {'payload.identity': ident, 'publisher': 'system'}})
    return publish_tx(db, STREAM, 'self.wake', {'identity': ident, 'text': PROMPT},
                      'system', f'self-wake:{ident}:{slot}')


async def _sample(service, path):
    return await asyncio.to_thread(telemetry.runtime_call, service, path)


async def poll(service, publish_tx, notify):
    # One lottery per wall minute, without catch-up. Re-evaluation after restart
    # uses the same draw and immutable publication ID, not a durable timer loop.
    now = time.time()
    slot = int(now // 60)
    if service.get('_self_wake_sample') == slot:
        return
    service['_self_wake_sample'] = slot
    hour = time.localtime(now).tm_hour
    candidates = []
    with contextlib.closing(dbs.reader(service['root'])) as db:
        for identity in dbs.objects(db, 'identities'):
            if not eligible(identity):
                continue
            local = identity.get('backend_location') == 'local'
            draw = random.Random(f"{identity['id']}:{slot}").random()
            # Reject above the theoretical ceiling before any sensor or HTTP work.
            if draw < probability(hour, local, 0, 0, 0, 0, 1800):
                candidates.append((identity, local, draw))
    if not candidates:
        return
    try:
        load = os.getloadavg()[0] / (os.cpu_count() or 1)
    except OSError:
        load = 0.5
    gpu = (await asyncio.to_thread(telemetry.host))['gpu_busy_percent']
    gpu = 50 if gpu is None else gpu
    generation = telemetry.generation((await _sample(service, 'telemetry')).get('generation'))
    queued, running = generation['queued'], generation['running']
    if queued is None or running is None:
        return
    for identity, local, draw in candidates:
        try:
            if draw >= probability(hour, local, gpu, load, queued, running, 1800):
                continue
            observed = await execution.snapshot(service, identity['instance'], _sample)
            if observed['phase'] != 'idle':
                continue
            last = observed['instance'].get('created_at', 0)
            for request in observed['requests']:
                last = max(last, request.get('completed_at') or request.get('created_at') or 0)
            if draw >= probability(hour, local, gpu, load, queued, running, now - last):
                continue
            with dbs.transaction(service['root']) as db:
                event = publish_if_current(db, identity, slot, publish_tx)
            if event:
                notify(service, event)
                service['wake'].set()
        except Exception as error:
            print(f"self-wake skipped for {identity['id']}: {error}", file=sys.stderr)
