"""One idle deadline per ephemeral origin, including every successor."""
import asyncio
import contextlib
import json
import logging
import math
import shutil
import time

from . import context, storage as dbs
from .job_lifecycle import job_origin
from .retention import _subscription_ephemeral_id


def seconds(config):
    value = config.get('ephemeral_retention_seconds', 24 * 60 * 60)
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError('ephemeral_retention_seconds must be positive and finite')
    return value


def touch(root, execution):
    with dbs.transaction(root) as db:
        if db.execute("SELECT 1 FROM objects WHERE kind='ephemera' AND id=?", (execution,)).fetchone():
            dbs.put(db, 'ephemeral_activity', execution, time.time())


def candidates(db, cutoff):
    groups = {}
    recent = set()
    for ident, origin, driver, stamp in db.execute("""
        SELECT e.id, coalesce(json_extract(e.body,'$.origin'),e.id), json_extract(e.body,'$.driver'),
            max(coalesce(json_extract(e.body,'$.created_at'),0),
                coalesce(json_extract(e.body,'$.completed_at'),0),
                coalesce(json_extract(e.body,'$.updated_at'),0),
                coalesce(json_extract(e.body,'$.disconnected_at'),0),
                coalesce(json_extract(e.body,'$.last_activity_at'),0),
                coalesce(cast(a.body as real),0))
        FROM objects e LEFT JOIN objects a ON a.kind='ephemeral_activity' AND a.id=e.id
        WHERE e.kind='ephemera'"""):
        job_origin({'id': ident, 'origin': origin})
        groups.setdefault(origin, {})[ident] = driver
        if stamp > cutoff:
            recent.add(ident)
    groups = {o:g for o,g in groups.items() if o not in recent and recent.isdisjoint(g)}
    if not groups:
        return {}
    for row in db.execute("""SELECT publisher,json_extract(payload,'$.to'),
            json_extract(payload,'$.execution'),json_extract(payload,'$.job')
            FROM events WHERE at>? AND (stream IN ('agent.messages','agent.jobs','agent.lifecycle') OR stream LIKE 'agent.lifecycle.%')
            UNION ALL SELECT e.publisher,d.target,json_extract(s.body,'$.execution'),NULL
            FROM events e LEFT JOIN deliveries d ON d.event=e.id
            LEFT JOIN objects s ON s.kind='subscriptions' AND s.id=d.subscription WHERE e.at>?""",
                          (cutoff, cutoff)):
        recent.update(row)
    return {o:g for o,g in groups.items() if o not in recent and recent.isdisjoint(g)}


def scan(root, cutoff):
    with contextlib.closing(dbs.reader(root)) as db:
        return candidates(db, cutoff)


def erase(db, groups, *, wipe_ids=None):
    ids = set(groups).union(wipe_ids or (), *groups.values())
    db.execute('CREATE TEMP TABLE expired(id TEXT PRIMARY KEY)')
    db.executemany('INSERT INTO expired VALUES(?)', ((i,) for i in ids))
    db.execute("""DELETE FROM objects WHERE kind='completed_inputs' AND id IN
        (SELECT json_extract(body,'$.request') FROM objects WHERE kind='ephemera' AND id IN expired)""")
    streams = {'agent.lifecycle.' + i for i in ids}
    sources = set()
    if wipe_ids is not None:
        for schedule in dbs.objects(db, 'scheduled_jobs'):
            if schedule.get('notify_identity') in ids:
                sources.add(schedule['source'])
                streams.add(schedule['stream'])
                db.execute("DELETE FROM objects WHERE kind='scheduled_jobs' AND id=?", (schedule['id'],))
    for kind, ident in db.execute("""SELECT kind,id FROM objects WHERE kind IN ('streams','sources')
                                   AND json_extract(body,'$.owner') IN expired"""):
        (streams if kind == 'streams' else sources).add(ident)
    subs = {s['id'] for s in dbs.objects(db,'subscriptions')
            if _subscription_ephemeral_id(s, ids) or s.get('stream') in streams
            or (s.get('equals') or {}).get('payload.to') in ids}
    for table, values in [('dead_streams', streams), ('dead_subs', subs), ('dead_sources', sources)]:
        db.execute(f'CREATE TEMP TABLE {table}(id TEXT PRIMARY KEY)')
        db.executemany(f'INSERT INTO {table} VALUES(?)', ((v,) for v in values))
    db.execute("""CREATE TEMP TABLE dead_events AS SELECT id FROM events
        WHERE stream IN dead_streams OR publisher IN expired
        OR (stream='agent.tasks' AND json_extract(payload,'$.task') IN expired)
        OR (json_extract(payload,'$.evaluator') IN expired AND type='evaluation.confirmed')
        OR (stream='agent.messages' AND json_extract(payload,'$.to') IN expired)
        OR (stream IN ('agent.jobs','agent.lifecycle') AND
            (json_extract(payload,'$.execution') IN expired OR json_extract(payload,'$.job') IN expired))""")
    if wipe_ids is not None:
        db.execute("""INSERT INTO dead_events SELECT id FROM events WHERE id NOT IN dead_events AND (
            json_extract(payload,'$.to') IN expired OR json_extract(payload,'$.identity') IN expired
            OR json_extract(payload,'$.instance') IN expired OR json_extract(payload,'$.execution') IN expired
            OR id IN (SELECT json_extract(body,'$.event_id') FROM objects
                WHERE kind='telegram_reply_state' AND json_extract(body,'$.identity') IN expired
                AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.event=json_extract(body,'$.event_id')
                    AND d.target NOT IN expired)))""")
        db.execute("""DELETE FROM objects WHERE
            (kind='completed_inputs' AND id IN (SELECT json_extract(payload,'$.id') FROM events
                WHERE id IN dead_events AND type='execution.request.complete'))
            OR (kind='publication_conflicts' AND json_extract(body,'$.publisher') IN expired)
            OR (kind IN ('context_controls','context_resets','backend_changes','respawns')
                AND (json_extract(body,'$.instance') IN expired OR json_extract(body,'$.identity') IN expired))
            OR (kind='telegram_reply_state' AND json_extract(body,'$.identity') IN expired)""")
    db.execute("""INSERT INTO dead_events SELECT id FROM events
        WHERE publisher LIKE 'sink:%' AND causation IN dead_events""")
    db.execute("""CREATE TEMP TABLE dead_deliveries AS SELECT id,
        CASE WHEN json_valid(request) THEN json_extract(request,'$.id') ELSE request END AS request
        FROM deliveries WHERE event IN dead_events OR subscription IN dead_subs OR target IN expired
        OR (json_valid(request) AND (json_extract(request,'$.job') IN expired
             OR json_extract(request,'$._recipient') IN expired))""")
    # Outbound effect keys are derived from delivery and contiguous operation index.
    for delivery, in db.execute('SELECT id FROM dead_deliveries'):
        index = 0
        while db.execute("DELETE FROM objects WHERE kind='effects' AND id=?",
                         (dbs.digest([delivery,index]),)).rowcount:
            index += 1
    db.execute("""DELETE FROM objects WHERE
        (kind IN ('actors','ephemera','ephemeral_activity','backend_policies','control_intents',
         'job_lifecycle_observations','job_observation_errors','tool_waits','previous_transcripts',
         'evaluations','context_controls') AND id IN expired)
        OR (kind='tool_waits' AND substr(id,6,instr(substr(id,6),':')-1) IN expired)
        OR (kind='attachment_route_receipts' AND json_extract(body,'$.event_id') IN dead_events)
        OR (kind='context_controls' AND substr(id,1,instr(id,':')-1) IN expired)
        OR (kind IN ('sources','source_status','cursors') AND id IN dead_sources)
        OR (kind='subscriptions' AND id IN dead_subs)
        OR (kind='streams' AND id IN dead_streams)
        OR (kind IN ('event_labels','respawns','obligations','publication_conflicts') AND id IN dead_events)
        OR (kind IN ('effects','obligations','backend_changes','respawns','evaluations','control_intents','task_watches','followups','context_controls') AND
            (json_extract(body,'$.execution') IN expired OR json_extract(body,'$.owner') IN expired
             OR json_extract(body,'$.task') IN expired OR json_extract(body,'$.resolved_task') IN expired
             OR json_extract(body,'$.event') IN dead_events OR json_extract(body,'$.delivery') IN
                (SELECT id FROM dead_deliveries)))
        OR (kind='completed_inputs' AND (id IN (SELECT request FROM dead_deliveries)
            OR id IN (SELECT 'delivery_' || id FROM dead_deliveries)
            OR id IN (SELECT 'complete_nudge_' || id FROM expired)))""")
    db.execute('DELETE FROM delivery_acks WHERE delivery IN (SELECT id FROM dead_deliveries) OR ack_execution IN expired')
    db.execute('DELETE FROM deliveries WHERE id IN (SELECT id FROM dead_deliveries)')
    db.execute("""DELETE FROM objects WHERE (kind='chat_request' AND id IN dead_events)
        OR (kind='telegram_reply_state' AND json_extract(body,'$.event_id') IN dead_events)
        OR (kind IN ('context_controls','context_resets') AND id IN
            (SELECT 'execution:' || id FROM expired))
        OR (kind='service_status' AND (id IN (SELECT 'viewer.' || id FROM expired)
            OR id IN (SELECT 'context_pressure.' || id FROM expired)
            OR id IN (SELECT 'identity_create_error:' || id FROM expired)))""")
    db.execute('DELETE FROM events WHERE id IN dead_events')
    return [r[0] for r in db.execute('SELECT id FROM dead_events')]


def claim(root, cutoff, expected):
    with dbs.transaction(root) as db:
        current = candidates(db, cutoff)
        groups = {o:g for o,g in expected.items() if current.get(o) == g}
        if not groups:
            return 0
        events = erase(db, groups)
        dbs.put(db, 'expiry_cleanup', dbs.identifier('cleanup'), {'groups':groups, 'events':events})
        return len(groups)


def clean_files(root, pending):
    from . import chat_media
    chat_media.collect(root)
    for origin, group in pending['groups'].items():
        for ident in {origin, *group}:
            folder = root / 'ephemera' / ident
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                shutil.rmtree(folder)
    events = set(pending['events'])
    if events:
        with contextlib.closing(dbs.reader(root)) as db:
            directories = [context.identity_directory(root, row) for row in dbs.objects(db,'identities')]
            directories.extend(root / 'ephemera' / row[0] for row in db.execute(
                "SELECT DISTINCT coalesce(json_extract(body,'$.origin'),id) FROM objects WHERE kind='ephemera'"))
        for directory in directories:
            for folder, suffix in [(directory/'events','.json'), (directory/'context/event_delivery_times','.txt')]:
                if folder.is_dir() and not folder.is_symlink():
                    for path in folder.iterdir():
                        if path.suffix == suffix and path.stem in events:
                            path.unlink(missing_ok=True)
            window = directory/'context/window.json'
            if window.is_file() and not window.is_symlink():
                try:
                    data = json.loads(window.read_text())
                except (FileNotFoundError, ValueError):
                    continue
                if isinstance(data,dict) and events.intersection(data.get('events',[])):
                    data['events'] = [i for i in data['events'] if i not in events]
                    context.atomic(window, json.dumps(data,indent=2)+'\n')



def managed(groups):
    return [i for g in groups.values() for i,driver in g.items() if driver != 'external']


async def drain(service, runtime):
    root = service['root']
    with contextlib.closing(dbs.reader(root)) as db:
        batches = list(db.execute("SELECT id,body FROM objects WHERE kind='expiry_cleanup'"))
    for key, raw in batches:
        pending = json.loads(raw)
        try:
            if 'groups' in pending:
                await asyncio.to_thread(clean_files, root, pending)
                pending = {'ids':managed(pending['groups'])}
                with dbs.transaction(root) as db:
                    dbs.put(db,'expiry_cleanup',key,pending)
            if pending['ids']:
                result = await runtime(service,'expiry/purge',pending)
                if not result['done']:
                    with dbs.transaction(root) as db:
                        dbs.put(db,'expiry_cleanup',key,{'ids':result['pending']})
                    continue
            with dbs.transaction(root) as db:
                db.execute("DELETE FROM objects WHERE kind='expiry_cleanup' AND id=?",(key,))
        except Exception:
            logging.exception('Expired ephemeral cleanup will retry')


async def prune(service, runtime, now=None):
    cutoff = (time.time() if now is None else now) - seconds(service['config'])
    groups = await asyncio.to_thread(scan, service['root'], cutoff)
    ids = managed(groups)
    if ids:
        recent = set(await runtime(service,'expiry/recent',{'ids':ids,'cutoff':cutoff}))
        groups = {o:g for o,g in groups.items() if recent.isdisjoint(g)}
    count = await asyncio.to_thread(claim, service['root'], cutoff, groups) if groups else 0
    if count and service.get('router') is not None:
        # The roster changed without publishing an event. Wake live views
        # immediately, even if scheduler cleanup has to retry.
        service['router'].notify({}, deliveries_created=False)
    await drain(service, runtime)
    return count


async def run(service, runtime):
    next_retired = 0
    while True:
        try:
            count = await prune(service, runtime)
            if count:
                logging.info('Expired %d idle ephemera', count)
        except Exception:
            logging.exception('Ephemeral expiry will retry')
        if time.monotonic() >= next_retired:
            try:
                from . import chat_media
                await asyncio.to_thread(chat_media.collect, service['root'])
                await prune_retired(service, runtime)
                next_retired = time.monotonic() + 1800
            except Exception:
                logging.exception('Retired session cleanup will retry')
        await asyncio.sleep(min(60, seconds(service['config'])))


def retired_sessions(db, cutoff):
    """Only superseded persistent actors. The scheduler dates legacy stops."""
    identities = [i for i in dbs.objects(db, 'identities') if i.get('instance')]
    current = {i['instance'] for i in identities}
    owners = {i['id'] for i in identities}
    retired = {}
    for key, body, previous in db.execute("""
            SELECT a.id,a.body,p.body FROM objects a LEFT JOIN objects p
            ON p.kind='previous_transcripts' AND p.id=a.id
            WHERE a.kind='actors' AND json_extract(a.body,'$.ephemeral')=0
            AND NOT EXISTS (SELECT 1 FROM objects e WHERE e.kind='ephemera' AND e.id=a.id)"""):
        actor = json.loads(body)
        if key in current or actor.get('execution') != key or actor.get('identity') not in owners:
            continue
        prior = json.loads(previous) if previous else {}
        if previous and (prior.get('kind') != 'persistent' or prior.get('identity') != actor['identity']
                         or (prior.get('retired_at') or 0) > cutoff):
            continue
        retired[key] = actor['identity']
    return retired


async def prune_retired(service, runtime):
    root = service['root']
    cutoff = time.time() - 14 * 86400
    with contextlib.closing(dbs.reader(root)) as db:
        candidates = retired_sessions(db, cutoff)
    if not candidates:
        return 0
    # Only the scheduler can certify the stop time and worker quiescence.
    removed = await runtime(service, 'expiry/retired', {'ids': sorted(candidates)})
    if not removed:
        return 0
    with dbs.transaction(root) as db:
        eligible = retired_sessions(db, cutoff)
        for key in removed:
            if key not in candidates or eligible.get(key) != candidates[key]:
                continue
            owner = dbs.require(db, 'identities', candidates[key])
            previous = dbs.get(db, 'previous_transcripts', key)
            if previous and previous.get('path'):
                folder = context.identity_directory(root, owner) / 'previous'
                # A migration can leave a stale absolute path. Only the owning
                # identity's exact execution filename is eligible for removal.
                if not folder.is_symlink() and key == previous.get('execution'):
                    (folder / (key + '.json')).unlink(missing_ok=True)
            db.execute("""DELETE FROM objects WHERE id=? AND kind IN
                ('actors','previous_transcripts','tool_waits','control_intents','job_observation_errors')""",
                (key,))
    return len(removed)
