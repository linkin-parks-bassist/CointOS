"""Small model-facing job receipts; internal/admin snapshots retain full evidence."""
from collections import Counter


def job(record, observed=None, *, requested=None, subscriptions=None, controls=None):
    observed = observed or record.get('runtime_status') or {}
    instance = observed.get('instance') or {}
    ident = record.get('id') or instance.get('id')
    origin = record.get('origin', ident)
    view = {'id':ident, 'origin':origin, 'current_id':ident,
            'state':(observed.get('phase') or 'unknown') if observed else record.get('state','unknown'),
            'state_source':'runtime' if observed else record.get('state_source','admission'),
            'runtime_revision':observed.get('revision',record.get('runtime_revision')),
            'lifecycle_stream':'agent.lifecycle.'+origin if origin else None}
    for key in ('name','title','parent','parent_job','request','backend','station','admission','held','completion','parent_knowledge','notify_parent','include_history','error'):
        if key in record and (record[key] is None or type(record[key]) in (str,int,float,bool)):
            view[key]=record[key]
    options = record.get('options') if isinstance(record.get('options'), dict) else {}
    priority = instance.get('priority', options.get('priority', 0))
    weight = instance.get('weight', options.get('weight', 1))
    if type(priority) is int:
        view['priority'] = priority
    if isinstance(weight, (int, float)) and not isinstance(weight, bool):
        view['weight'] = weight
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
