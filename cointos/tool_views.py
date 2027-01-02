"""Small model-facing job receipts; internal/admin snapshots retain full evidence."""
from collections import Counter
import math
import time


def _timestamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    return None


def _last_activity_at(observed):
    """Return the latest real child activity epoch float from runtime observation, or None."""
    if not isinstance(observed, dict) or not observed:
        return None
    candidates = [observed.get('last_activity_at')]
    activity = observed.get('activity')
    if isinstance(activity, dict):
        candidates.extend((activity.get('since'), activity.get('turn_since'), activity.get('last_activity_at')))
    instance = observed.get('instance')
    if isinstance(instance, dict):
        candidates.extend((instance.get('last_activity_at'), instance.get('updated_at'), instance.get('completed_at')))
    requests = observed.get('requests')
    if isinstance(requests, list):
        for item in requests:
            if isinstance(item, dict):
                candidates.extend((
                    item.get('completed_at'), item.get('admitted_at'),
                    item.get('started_at'), item.get('updated_at'),
                ))
    stamps = [ts for ts in (_timestamp(v) for v in candidates) if ts is not None]
    return max(stamps) if stamps else None


def job(record, observed=None, *, requested=None, subscriptions=None, controls=None, now=None):
    observed = observed or record.get('runtime_status') or {}
    instance = observed.get('instance') or {}
    ident = record.get('id') or instance.get('id')
    origin = record.get('origin', ident)
    last_activity_at = _last_activity_at(observed)
    current_time = time.time() if now is None else float(now)
    idle_seconds = round(max(0.0, current_time - last_activity_at), 1) if last_activity_at is not None else None
    view = {'id':ident, 'origin':origin, 'current_id':ident,
            'state':(observed.get('phase') or 'unknown') if observed else record.get('state','unknown'),
            'state_source':'runtime' if observed else record.get('state_source','admission'),
            'runtime_revision':observed.get('revision',record.get('runtime_revision')),
            'lifecycle_stream':'agent.lifecycle.'+origin if origin else None,
            'last_activity_at': last_activity_at,
            'idle_seconds': idle_seconds}
    for key in ('name','title','parent','parent_job','request','backend','station','admission','held','completion','parent_knowledge','notify_parent','include_history','error'):
        if key in record and (record[key] is None or type(record[key]) in (str,int,float,bool)):
            view[key]=record[key]
    options = record.get('options') if isinstance(record.get('options'), dict) else {}
    priority = instance.get('priority', options.get('priority', 1))
    if isinstance(priority, (int, float)) and not isinstance(priority, bool):
        view['priority'] = priority
    if record.get('parent_job'):
        view['parent']=record['parent_job']
    for key in ('last_error','configuration_error'):
        if isinstance(instance.get(key),str):view[key]=instance[key]
    result=instance.get('result') if isinstance(instance.get('result'),str) else record.get('result')
    if isinstance(result,str):view['result']=result
    if requested is not None:view['requested']=requested
    requests=observed.get('requests')
    counts=Counter(item.get('state') for item in requests if isinstance(item,dict)) if isinstance(requests,list) else None
    view['input_counts']=dict(counts) if counts is not None else None
    if subscriptions is not None:
        view['subscriptions']=[item['id'] for item in subscriptions if isinstance(item,dict) and isinstance(item.get('id'),str)]
        view['streams']=list(dict.fromkeys(item['stream'] for item in subscriptions if isinstance(item,dict) and isinstance(item.get('stream'),str)))
    if controls:
        latest=max(controls,key=lambda item:item.get('sequence',0))
        view['control']={key:latest[key] for key in ('id','action','state','sequence','error') if key in latest}
    return view
