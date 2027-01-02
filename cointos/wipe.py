"""Operator removal of one logical agent and its dependent jobs."""
import asyncio
from contextlib import closing

from aiohttp import web

from . import expiry, storage


def targets(db, ident, kind):
    identity = storage.get(db, 'identities', ident) if kind != 'ephemera' else None
    job = storage.get(db, 'ephemera', ident) if not identity and kind != 'identities' else None
    if not identity and not job:
        return None, set(), {}
    persistent = set()
    if identity:
        persistent.add(identity['instance'])
        for key, in db.execute("""SELECT id FROM objects WHERE json_extract(body,'$.identity')=?
                AND ((kind='actors' AND NOT json_extract(body,'$.ephemeral'))
                OR (kind='previous_transcripts' AND json_extract(body,'$.kind')='persistent'))""", (ident,)):
            persistent.add(key)
    jobs = storage.objects(db, 'ephemera')
    selected = {job.get('origin') or ident} if job else set()
    groups = {}
    while True:
        before = len(selected)
        for child in jobs:
            key = child['id']
            origin = child.get('origin') or key
            if ((identity and child.get('parent') == ident) or origin in selected
                    or child.get('parent_job') in selected):
                selected.update((origin, key))
                groups.setdefault(origin, {})[key] = child.get('driver')
        if len(selected) == before:
            return identity, persistent, groups


def _erase(state, ident, kind, key, expected):
    from . import service
    identity, persistent, groups = expected
    with storage.transaction(state['root']) as db:
        if targets(db, ident, kind) != expected:
            raise web.HTTPServiceUnavailable()
        events = expiry.erase(db, groups, wipe_ids=persistent | ({ident} if identity else set()))
        if identity:
            service._cleanup_deleted_identity(state, db, identity)
            db.execute("DELETE FROM objects WHERE kind IN ('identities','imports') AND id=?", (ident,))
        receipt = {'groups': groups, 'events': events}
        storage.put(db, 'wipe_receipts', key, receipt)
        return receipt


async def agent(state, ident, operation, kind=None):
    from . import service
    root = state['root']
    # Only a non-reversible replay key remains after success. A lost response
    # must not allow the same command to destroy a newly created namesake.
    key = storage.digest(['wipe', ident, operation])
    async with state['delivery_lock']:
        with closing(storage.reader(root)) as db:
            receipt = storage.get(db, 'wipe_receipts', key)
            if receipt is None:
                identity, persistent, groups = targets(db, ident, kind)
        if receipt is None:
            if not identity and not groups:
                with storage.transaction(root) as db:
                    storage.put(db, 'wipe_receipts', key, {})
                return {'accepted': True}
            ids = sorted(persistent.union(expiry.managed(groups)))
            for name in {*ids, *groups, *(i for group in groups.values() for i in group)}:
                service.named(name)
            if ids:
                try:
                    result = await service.runtime(state, 'expiry/wipe', {'ids': ids})
                except (OSError, TimeoutError, ValueError) as error:
                    raise web.HTTPServiceUnavailable() from error
                if not result['done']:
                    raise web.HTTPServiceUnavailable()
            try:
                receipt = await asyncio.to_thread(_erase, state, ident, kind, key,
                                                  (identity, persistent, groups))
            except OSError as error:
                raise web.HTTPServiceUnavailable() from error
            for owner in ids:
                service._clear_delivery_backoff(state, target=ident, execution=owner)
            state.pop('_dashboard_cache', None)
            service._notify_sources(state)
        if receipt:
            try:
                await asyncio.to_thread(expiry.clean_files, root, receipt)
            except OSError as error:
                raise web.HTTPServiceUnavailable() from error
            with storage.transaction(root) as db:
                storage.put(db, 'wipe_receipts', key, {})
    return {'accepted': True}
