"""Pluggable outbound effects with durable per-operation receipts."""
import asyncio
import contextlib
import importlib
from . import storage as dbs


async def deliver(service, row, subscription, event, publish):
    with contextlib.closing(dbs.connect(service['root'])) as db:
        sink = dbs.require(db, 'sinks', subscription['sink'])
    if not sink.get('enabled', True):
        return
    try:
        adapter = importlib.import_module(sink['module'])
        operations = adapter.plan(sink, event)
    except (ValueError, TypeError) as error:
        # The adapter rejected this payload: deterministic, and nothing was attempted.
        with dbs.transaction(service['root']) as db:
            db.execute('UPDATE deliveries SET status=?,error=? WHERE id=?',
                ('failed', f'outbound plan rejected the payload: {error}', row['id']))
        return
    except Exception:
        with dbs.transaction(service['root']) as db:
            db.execute('UPDATE deliveries SET status=?,error=? WHERE id=?',
                ('uncertain', 'outbound plan unavailable; retrying without attempting effects', row['id']))
        return
    for index, operation in enumerate(operations):
        key = dbs.digest([row['id'], index])
        fingerprint = dbs.digest(operation)
        with dbs.transaction(service['root']) as db:
            old = dbs.get(db, 'effects', key)
            if old:
                old_fingerprint = old.get('fingerprint', dbs.digest(old['operation']))
                if old_fingerprint != fingerprint or old['operation'] != operation:
                    raise ValueError('outbound operation changed during replay')
                if old['state'] == 'accepted':
                    continue
                attempts = int(old.get('attempts', 0 if old['state'] == 'pending' else 1)) + 1
                last_error = old.get('error') or (old.get('receipt') or {}).get('error')
            else:
                attempts = 1
                last_error = None
            dbs.put(db, 'effects', key, {
                'id': key,
                'fingerprint': fingerprint,
                'operation': operation,
                'state': 'sending',
                'attempts': attempts,
                'error': last_error,
            })
            db.execute('UPDATE deliveries SET status=? WHERE id=?', ('sending', row['id']))
        try:
            result = await asyncio.to_thread(adapter.execute, sink, operation)
        except Exception as exc:
            detail = str(exc).strip()
            message = f'outbound transport failed: {detail}' if detail else 'outbound transport failed; acceptance unknown'
            result = {'ok': False, 'error': message}
        if not isinstance(result, dict):
            result = {'ok': False, 'error': 'outbound transport returned invalid response'}
        state = 'accepted' if result.get('ok') else 'uncertain'
        error = None if state == 'accepted' else result.get('error', 'outbound request refused')
        with dbs.transaction(service['root']) as db:
            dbs.put(db, 'effects', key, {
                'id': key,
                'fingerprint': fingerprint,
                'operation': operation,
                'state': state,
                'attempts': attempts,
                'error': error,
                'receipt': result,
            })
            if state == 'accepted' and sink.get('receipt_stream'):
                publish(db, sink['receipt_stream'], sink.get('receipt_type', 'delivery.accepted'),
                    {'sender': event['publisher'], 'source_event': event['id'], 'operation': operation,
                     'receipt': result, 'text': operation.get('parameters', {}).get('text', '')},
                    'sink:' + sink['id'], 'receipt:' + key, event['id'])
            if state != 'accepted':
                db.execute('UPDATE deliveries SET status=?,error=? WHERE id=?', (state, error, row['id']))
                return
    with dbs.transaction(service['root']) as db:
        db.execute('UPDATE deliveries SET status=?,error=NULL WHERE id=?', ('accepted', row['id']))
