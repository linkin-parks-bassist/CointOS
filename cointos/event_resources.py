"""Owned durable streams and source configuration through the ordinary agent tools."""
import math
from pathlib import Path
import time
from . import backend_access, sources, spawning, storage as dbs

KINDS={
    'filesystem':{'path','glob','file','initial'},
    'timer':{'at','daily','every_seconds','cron','timezone','missed','message','when'},
    'metric':{'when','trigger','for_seconds','cooldown_seconds','message'},
    'startup':{'message'},
    'plugin':{'plugin','parameters'},
}


def _named(value):
    from .service import named
    return named(value)


def read_roots(binding):
    if 'filesystem_roots' not in binding:
        return None
    roots=binding['filesystem_roots']
    return list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in
        [*roots,*binding.get('read_paths',[]),*binding.get('knowledge_read',[])]))


def forbidden_roots(binding):
    return list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in binding.get('forbidden_roots', [])))


def _receipt(source):
    return {key:source[key] for key in ('id','kind','stream','enabled','poll_seconds','when','trigger','for_seconds','cooldown_seconds','allowed_providers','burst_seconds','truncate','preempt') if key in source}


def _configuration(service,binding,body):
    kind=body.get('kind')
    if kind not in KINDS:raise ValueError('source kind must be filesystem, timer, metric, startup or plugin')
    unknown=body.keys()-({'id','stream','kind','enabled','poll_seconds'}|KINDS[kind])
    if unknown:raise ValueError('unknown source arguments: '+', '.join(sorted(unknown)))
    if type(body.get('enabled',True)) is not bool:raise ValueError('enabled must be boolean')
    default_interval = 10.0 if kind == 'metric' else service['config'].get('poll_seconds', 1)
    interval=body.get('poll_seconds', default_interval)
    if type(interval) not in (int,float) or not math.isfinite(interval) or interval<=0:raise ValueError('poll_seconds must be finite and positive')
    if kind == 'metric' and interval < 2.0:
        interval = 2.0
    value={'kind':kind,'stream':_named(body.get('stream')),'enabled':body.get('enabled',True),'poll_seconds':interval}
    value.update({key:body[key] for key in KINDS[kind] if key in body})
    if kind=='filesystem':
        if not isinstance(body.get('path'),str) or not body['path'].strip():raise ValueError('filesystem source requires a path')
        raw_path=Path(body['path']).expanduser()
        if not raw_path.is_absolute() and binding.get('directory'):
            raw_path=Path(binding['directory']).expanduser()/raw_path
        path=raw_path.resolve();roots=read_roots(binding);forbidden=forbidden_roots(binding)
        if roots is not None and not any(path.is_relative_to(Path(root)) for root in roots):raise ValueError('source path is outside station read grants')
        if any(path.is_relative_to(Path(denied)) for denied in forbidden):raise ValueError('source path overlaps protected root')
        pattern=body.get('glob','*')
        if not isinstance(pattern,str) or not pattern or Path(pattern).is_absolute() or '..' in Path(pattern).parts:raise ValueError('glob must remain under source path')
        if type(body.get('file',False)) is not bool:raise ValueError('file must be boolean')
        if body.get('initial','baseline') not in ('baseline','all'):raise ValueError('initial must be baseline or all')
        value.update(path=str(path),read_roots=roots,file=path.is_file() if path.exists() else body.get('file',False),glob=pattern,initial=body.get('initial','baseline'))
        if forbidden:value['forbidden_roots']=forbidden
    elif kind=='timer':
        if sum(key in body for key in ('at','daily','every_seconds','cron'))!=1:raise ValueError('select exactly one timer schedule')
        if value.get('when') is not None:
            roots=read_roots(binding);forbidden=forbidden_roots(binding)
            if roots is not None:value['read_roots']=roots
            if forbidden:value['forbidden_roots']=forbidden
        sources.timer(value,None,time.time())
    elif kind=='metric':
        if value.get('when') is None:raise ValueError('metric source requires a when condition')
        roots=read_roots(binding);forbidden=forbidden_roots(binding)
        if roots is not None:value['read_roots']=roots
        if forbidden:value['forbidden_roots']=forbidden
        sources.metric({**value, '_validate_only': True}, None, time.time())
    elif kind=='startup':
        if 'message' in value and not isinstance(value['message'],str):raise ValueError('message must be text')
    else:
        registry=service['config'].get('source_plugins',{})
        plugin=registry.get(body.get('plugin'))
        if not isinstance(plugin,dict) or not isinstance(plugin.get('module'),str):raise ValueError('source plugin is not configured')
        parameters=body.get('parameters',{})
        if not isinstance(parameters,dict) or set(parameters)-set(plugin.get('configurable',[])):raise ValueError('plugin parameters exceed configured grant')
        reserved={'id','kind','stream','owner','created_by','module','read_roots','forbidden_roots','enabled','poll_seconds'}
        if reserved & parameters.keys():raise ValueError('plugin parameters cannot change source authority')
        defaults=plugin.get('defaults',{})
        if not isinstance(defaults,dict) or reserved & defaults.keys():raise ValueError('invalid trusted plugin defaults')
        forbidden=forbidden_roots(binding)
        value={**defaults,**parameters,**value,'module':plugin['module'],'read_roots':read_roots(binding),**({'forbidden_roots':forbidden} if forbidden else {})}
    return value


def manage(service,actor,identity,binding,name,body):
    owner=actor['identity']
    synthetic=owner=='__interactive__' and actor.get('ephemeral')
    baseline=None
    if name=='configure_source':
        prepared=_configuration(service,binding,body)
        if prepared['kind']=='filesystem' and prepared['initial']=='baseline':
            if Path(prepared['path']).exists():
                _,baseline=sources.files(prepared,None,time.time())
            else:
                baseline={'files':{},'revision':0}
    with dbs.transaction(service['root']) as db:
        if synthetic:
            job=dbs.require(db,'ephemera',actor['execution'])
            if job['parent']!=owner:raise ValueError('job belongs to another identity')
            owner=job.get('origin',job['id'])
            identity={**identity, 'allowed_providers': backend_access.bind(db, job)['allowed_providers']}
        else:
            identity=backend_access.bind(db, dbs.require(db,'identities',owner))
        if name=='create_stream':
            if set(body)-{'id','local_only','allowed_providers','delivery_mode','burst_seconds','truncate','preempt'}:raise ValueError('unknown stream arguments')
            ident=_named(body.get('id'));existing=dbs.get(db,'streams',ident)
            if 'local_only' in body and type(body['local_only']) is not bool:raise ValueError('local_only must be boolean')
            req_norm = spawning.normalize_providers({k: body[k] for k in ('local_only', 'allowed_providers') if k in body})
            if existing and existing.get('owner')!=owner:raise ValueError('stream is not owned by this identity')
            record=spawning.normalize_providers(existing) if existing else {'id':ident,'owner':owner,'created_by':actor['execution']}
            eff_ap = spawning.intersect_allowed_providers(record, req_norm, binding, identity)
            if eff_ap is not None:
                record['allowed_providers'] = eff_ap
            else:
                record.pop('allowed_providers', None)
            if 'preempt' in body:
                from .context import validate_preempt
                record['preempt'] = validate_preempt(body['preempt'])
            if 'truncate' in body:
                from .context import validate_truncate
                record['truncate'] = validate_truncate(body['truncate'])
            if 'burst_seconds' in body:
                from .context import validate_burst_seconds
                record['burst_seconds'] = validate_burst_seconds(body['burst_seconds'])
            if 'delivery_mode' in body:
                from .context import validate_delivery_mode
                record['delivery_mode']=validate_delivery_mode(body['delivery_mode'])
            dbs.put(db,'streams',ident,record)
            if '*' not in identity['publish'] and ident not in identity['publish']:identity['publish'].append(ident)
            if not synthetic:dbs.put(db,'identities',owner,identity)
            from .service import ensure_system_subscriptions
            ensure_system_subscriptions(db)
            return _receipt(record)
        if name=='list_sources':
            return [{**_receipt(row),'status':dbs.get(db,'source_status',row['id'])} for row in dbs.objects(db,'sources') if row.get('owner')==owner]
        if name not in ('configure_source','remove_source'):raise ValueError('unknown event resource tool')
        ident=_named(body.get('id'));existing=dbs.get(db,'sources',ident)
        if existing and existing.get('owner')!=owner:raise ValueError('source is not owned by this identity')
        if name=='remove_source':
            if existing is None:raise ValueError('source does not exist')
            existing['enabled']=False;dbs.put(db,'sources',ident,existing);return _receipt(existing)
        stream=dbs.get(db,'streams',prepared['stream'])
        if stream is None:raise ValueError('stream does not exist; create_stream first')
        if '*' not in identity['publish'] and prepared['stream'] not in identity['publish']:raise ValueError('stream publication is not granted')
        caller_ap = spawning.effective_allowed_providers(binding, identity)
        stream_ap = spawning.effective_allowed_providers(stream)
        if caller_ap is not None and (stream_ap is None or not (stream_ap <= caller_ap)):
            raise ValueError('local-only observations require a matching restricted stream')
        ignored={'enabled','poll_seconds','id','owner','created_by','generation'}
        producer=lambda value:{key:item for key,item in value.items() if key not in ignored}
        changed=existing is not None and producer(existing)!=producer(prepared)
        record={**prepared,'id':ident,'owner':owner,'created_by':(existing or {}).get('created_by',actor['execution']),
                'generation':(existing or {}).get('generation',0)+int(changed)}
        if changed:
            db.execute("DELETE FROM objects WHERE kind IN ('cursors','source_status') AND id=?",(ident,))
        dbs.put(db,'sources',ident,record)
        if baseline is not None and (existing is None or changed):dbs.put(db,'cursors',ident,baseline)
    return _receipt(record)
