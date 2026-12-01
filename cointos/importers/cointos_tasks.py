"""Read-only adapter for legacy task follow-ups; never admits or resumes factory work."""
import asyncio
import json
import urllib.request
from .. import obligations


def settled(task_id, ledger):
    tasks, records=ledger.get('tasks') or {},ledger.get('queue') or {}
    pending,seen=[task_id],set()
    while pending:
        key=pending.pop()
        if key in seen:continue
        seen.add(key)
        task,record=tasks.get(key),records.get(key)
        replacements=(record or {}).get('replaced_by') or []
        if replacements:
            if not record.get('project'):return False
            pending.extend(record['project']+':'+name for name in replacements)
        elif record is not None:
            if not record.get('done'):return False
        elif not task or task.get('status')!='done':return False
        owners={key}
        owners.update(t.get('id',k) for k,t in tasks.items() if t.get('record')==key or t.get('worker')==key or (t.get('repair_origin') or {}).get('task')==key)
        pending.extend(k for k,r in records.items() if r.get('proposed_by') in owners)
        for child in (((task or {}).get('receipt') or {}).get('evidence') or {}).get('handoff') or []:
            if child.get('name'):
                place=(record or {}).get('project') or (task or {}).get('place')
                if not place:return False
                pending.append(str(place)+':'+child['name'])
    return True


def read(url,timeout=30):
    with urllib.request.urlopen(url,timeout=timeout) as response:return json.load(response)


async def observe(service,config,publish):
    ledger=await asyncio.to_thread(read,config['url'],config.get('timeout',30))
    async def lookup(task):return {'state':'complete' if settled(task,ledger) else 'pending'}
    return await obligations.observe_watches(service,publish,lookup)
