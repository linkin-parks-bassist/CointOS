"""Small numeric projections and live controls for the runtime-owned scheduler."""
import math
from pathlib import Path
import time
from . import backend_profiles, local_agents, memory_guard, performance, store

_BACKEND_TUNING = ('chunk_tokens', 'read_chunk_tokens', 'initial_prefill_chunk_tokens')
_SCHEDULER_ONLY = (
    'slice_seconds', 'max_concurrent_local',
    'max_local_agents', 'max_local_exempt_agents',
    'local_agent_preempt_ratio', 'local_agent_aging_seconds',
    'local_agent_min_active_seconds', 'local_agent_overload_cap',
    'local_agent_overload_window_seconds', 'local_agent_overload_prefill_ratio',
    'local_agent_overload_hold_seconds', 'local_agent_min_headroom_bytes',
)
FIELDS = _BACKEND_TUNING + _SCHEDULER_ONLY
_INT_FIELDS = (
    'chunk_tokens', 'read_chunk_tokens', 'initial_prefill_chunk_tokens',
    'max_concurrent_local', 'max_local_agents', 'max_local_exempt_agents',
    'local_agent_overload_cap', 'local_agent_min_headroom_bytes',
)
_FLOAT_FIELDS = (
    'slice_seconds', 'local_agent_preempt_ratio', 'local_agent_aging_seconds',
    'local_agent_min_active_seconds', 'local_agent_overload_window_seconds',
    'local_agent_overload_prefill_ratio', 'local_agent_overload_hold_seconds',
)
_NONNEGATIVE_FIELDS = (
    'local_agent_min_active_seconds', 'local_agent_overload_hold_seconds',
    'local_agent_min_headroom_bytes',
)
_NATIVE_METRIC_KEYS=('generation_seconds','prefill_seconds','prefill_tokens','cache_tokens','kept_tokens','position')


def _num(value):
    return value if type(value) in (int,float) and math.isfinite(value) and value>=0 else None


def _sum_opt(values):
    items=[v for v in values if v is not None]
    return sum(items) if items else None


def settings(service):
    config=service['config'];backends=[b for b in config['backends'].values() if b['mode']=='step' and b['location']=='local']
    first=backends[0] if backends else {}
    return {'chunk_tokens':config.get('chunk_tokens',first.get('chunk_tokens',32)),
            'read_chunk_tokens':config.get('read_chunk_tokens',first.get('read_chunk_tokens',1024)),
            'initial_prefill_chunk_tokens':config.get('initial_prefill_chunk_tokens', first.get('initial_prefill_chunk_tokens',
                max(config.get('read_chunk_tokens',first.get('read_chunk_tokens',1024))*4,4096))),
            'slice_seconds':config['slice_seconds'],
            'max_concurrent_local':config.get('max_concurrent_local',4),
            'max_local_agents':config.get('max_local_agents', local_agents.DEFAULT_GENERAL_CAP),
            'max_local_exempt_agents':config.get('max_local_exempt_agents', local_agents.DEFAULT_EXEMPT_CAP),
            'local_agent_preempt_ratio':config.get('local_agent_preempt_ratio', local_agents.DEFAULT_PREEMPT_RATIO),
            'local_agent_aging_seconds':config.get('local_agent_aging_seconds', local_agents.DEFAULT_AGING_SECONDS),
            'local_agent_min_active_seconds':config.get('local_agent_min_active_seconds', local_agents.DEFAULT_MIN_ACTIVE_SECONDS),
            'local_agent_overload_cap':config.get('local_agent_overload_cap', local_agents.DEFAULT_OVERLOAD_CAP),
            'local_agent_overload_window_seconds':config.get('local_agent_overload_window_seconds', local_agents.DEFAULT_OVERLOAD_WINDOW_SECONDS),
            'local_agent_overload_prefill_ratio':config.get('local_agent_overload_prefill_ratio', local_agents.DEFAULT_OVERLOAD_PREFILL_RATIO),
            'local_agent_overload_hold_seconds':config.get('local_agent_overload_hold_seconds', local_agents.DEFAULT_OVERLOAD_HOLD_SECONDS),
            'local_agent_min_headroom_bytes':config.get('local_agent_min_headroom_bytes', local_agents.DEFAULT_MIN_HEADROOM_BYTES),
            'available':True,'can_control':bool(backends)}


def _validate_scheduler_field(key, value):
    if type(value) is bool or type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('scheduler values must be positive finite numbers')
    if key in _INT_FIELDS and type(value) is not int:
        raise ValueError('scheduler token and concurrency limits must be positive integers')
    if key == 'local_agent_preempt_ratio':
        if value < 1:
            raise ValueError('local_agent_preempt_ratio must be at least 1')
    elif key == 'local_agent_overload_prefill_ratio':
        if not 0 < value < 1:
            raise ValueError('local_agent_overload_prefill_ratio must be strictly between 0 and 1')
    elif key in _NONNEGATIVE_FIELDS:
        if value < 0:
            raise ValueError(key + ' must be nonnegative')
    elif value <= 0:
        raise ValueError('scheduler values must be positive')


def apply(service,body,*,persist=True,reconcile=True):
    if not isinstance(body,dict) or not body or set(body)-set(FIELDS):raise ValueError(
        'scheduler accepts ' + ', '.join(FIELDS))
    for key,value in body.items():
        _validate_scheduler_field(key, value)
    service['config'].update(body)
    if 'max_concurrent_local' in body:
        limit = body['max_concurrent_local']
        for pool_name, pool in service.get('admission_pools', {}).items():
            promoted = pool.set_max_concurrent(limit)
            queue = service.get('pools', {}).get(pool_name, {})
            for item in promoted:
                if item.restored and item.snapshot is not None:
                    job = queue.get(item.request_id)
                    if job is not None:
                        job['kv_snapshot'] = item.snapshot
                        job['snapshot_restored'] = True
    for backend in service['config']['backends'].values():
        if backend['mode']=='step' and backend['location']=='local':
            backend.update({key:value for key,value in body.items() if key in _BACKEND_TUNING})
    if persist:
        with store.transaction(service['root']) as db:
            key = backend_profiles.settings_key(service['config'])
            saved=store.get(db,'settings',key) or {}
            store.put(db,'settings',key,{**saved,**body})
            store.emit(db,'controller','scheduler.updated',body)
    if reconcile and any(key in _SCHEDULER_ONLY for key in body):
        from . import service as scheduler_service
        scheduler_service.reconcile_local_agents(service)
    return settings(service)


def progress(service,job,result):
    native=result.get('native_metrics') if isinstance(result,dict) and isinstance(result.get('native_metrics'),dict) else {}
    tokens=native.get('tokens')
    count=len(tokens) if isinstance(tokens,list) else 0
    seconds=_num(native.get('generation_seconds'))
    now=time.time()
    tracker=service.setdefault('perf_tracker',performance.PerformanceTracker())
    if count>0 and seconds and seconds>0:
        tracker.record_generation(count,seconds,draft_tokens=int(_num(native.get('draft_tokens')) or 0),
                                  draft_accepted=int(_num(native.get('draft_accepted_tokens')) or 0))
    prefill_tok=_num(native.get('prefill_tokens'))
    prefill_sec=_num(native.get('prefill_seconds'))
    if prefill_tok and prefill_sec and prefill_sec>0:
        tracker.record_prefill(prefill_tok,prefill_sec)
    step_rate=count/seconds if count>0 and seconds and seconds>0 else None
    if count>=16 and step_rate is not None:
        previous=service.get('native_performance',{}).get('generation_tps')
        service['native_performance']={'native_chunk_tps':step_rate,'generation_tps':step_rate if previous is None else .2*step_rate+.8*previous,'at':now}
    prev_job=job.get('native_metrics') if isinstance(job.get('native_metrics'),dict) else {}
    cleaned={key:_num(native.get(key)) for key in _NATIVE_METRIC_KEYS if _num(native.get(key)) is not None}
    chunk_tps=step_rate if step_rate is not None else _num(prev_job.get('native_chunk_tps'))
    if chunk_tps is not None:
        cleaned['native_chunk_tps']=chunk_tps
    prefill_rate=prefill_tok/prefill_sec if prefill_tok and prefill_sec and prefill_sec>0 else _num(prev_job.get('prefill_chunk_tps'))
    if prefill_rate is not None:
        cleaned['prefill_chunk_tps']=prefill_rate
    cleaned['updated_at']=now
    # A decoder can lose its resident KV and prefill again without losing its
    # generated tokens. Report the last completed operation, not just token age.
    phase='decode' if count else 'prefill' if prefill_tok else prev_job.get('phase')
    if phase is not None:
        cleaned['phase']=phase
    job['native_metrics']=cleaned
    owner=job.get('owner')
    if isinstance(owner,str) and owner:
        cache=service.setdefault('instance_performance',{})
        prev=cache.get(owner) or {}
        prev_ewma=_num(prev.get('live_ewma_tps'))
        entry={'native_chunk_tps':step_rate if step_rate is not None else _num(prev.get('native_chunk_tps')),
               'live_ewma_tps':(step_rate if prev_ewma is None else .2*step_rate+.8*prev_ewma) if step_rate is not None else prev_ewma,
               'cache_tokens':cleaned.get('cache_tokens',_num(prev.get('cache_tokens'))),
               'kept_tokens':cleaned.get('kept_tokens',_num(prev.get('kept_tokens'))),
               'prefill_tokens':cleaned.get('prefill_tokens',_num(prev.get('prefill_tokens'))),
               'updated_at':now}
        cache[owner]=entry


def resource_snapshot(service):
    """Router resource facts from live scheduler telemetry (configured catalog entries excluded)."""
    from cointos_router import from_telemetry
    return from_telemetry(snapshot(service))


def snapshot(service):
    jobs=[]
    by_owner={}
    paused_owners=service.get('paused_owners') or ()
    benched_owners=set((service.get('local_agents_status') or {}).get('benched_ids') or ())
    meter = service.get('throughput')
    has_phase_authority = hasattr(meter, 'active_phase')
    active_owner, active_phase = meter.active_phase() if has_phase_authority else (None, None)
    for pool in service.get('pools',{}).values():
        for job in pool.values():
            if job.get('request_metrics') is not None:
                continue  # Request observations also cover direct upstream-scheduler forwarding.
            owner=job.get('owner')
            if not isinstance(owner,str) or not owner:continue
            if job.get('paused') or owner in paused_owners:
                continue
            state=job.get('native') if isinstance(job.get('native'),dict) else {}
            native=job.get('native_metrics') if isinstance(job.get('native_metrics'),dict) else {}
            prompt_tokens=len(state['prompt']) if isinstance(state.get('prompt'),list) else 0
            generated_tokens=len(state['generated']) if isinstance(state.get('generated'),list) else 0
            reading=native.get('phase')=='prefill' or (prompt_tokens>0 and not generated_tokens)
            prefill_tokens=_num(state.get('prefill_tokens'))
            if prefill_tokens is None:prefill_tokens=_num(native.get('prefill_tokens'))
            prefill_seconds=_num(state.get('prefill_seconds'))
            if prefill_seconds is None:prefill_seconds=_num(native.get('prefill_seconds'))
            cache_tokens=_num(native.get('cache_tokens'))
            kept_tokens=_num(native.get('kept_tokens'))
            prefill_position=_num(state.get('prefill_position'))
            if prefill_position is None:prefill_position=_num(native.get('position'))
            if prefill_position is None and (cache_tokens or prefill_tokens):
                prefill_position=(cache_tokens or 0)+(prefill_tokens or 0)
            if prefill_position is not None and prompt_tokens>0:
                prefill_position=min(prompt_tokens,prefill_position)
            prefill_tps=_num(native.get('prefill_chunk_tps'))
            if prefill_tps is None and prefill_tokens and prefill_seconds and prefill_seconds>0:
                prefill_tps=prefill_tokens/prefill_seconds
            prefill_pct=min(100.0,(prefill_position/prompt_tokens)*100.0) if (prompt_tokens>0 and prefill_position is not None) else None
            decode_seconds=_num(state.get('decode_seconds'))
            active_decode_tps=generated_tokens/decode_seconds if generated_tokens>0 and decode_seconds and decode_seconds>0 else None
            chunk_tps=_num(native.get('native_chunk_tps'))
            stage = (job.get('step_observation') or {}).get('stage')
            if stage:
                reading = stage == 'prefill'
            benched = owner in benched_owners
            if benched:
                reading = executing = decoding = False
            elif has_phase_authority:
                if active_owner == owner:
                    executing = True
                    reading = active_phase == 'prefill'
                    decoding = active_phase == 'decode'
                else:
                    # Single-stream GPU: jobs in the pool not holding the current slice are queued.
                    reading = executing = decoding = False
            else:
                executing = bool(stage or prompt_tokens)
                decoding = stage == 'think' if stage else bool(generated_tokens and not reading)
            item={'instance':owner,'purpose':job.get('purpose','generation'),'prompt_tokens':prompt_tokens,'generated_tokens':generated_tokens,'reading':reading,
                  'executing':executing,
                  'decoding':decoding,
                  'benched':benched,
                  'queued_at':_num(job.get('queued_at')),
                  'last_step_phase':native.get('phase'),
                  'message_shapes':job.get('message_shapes',[]),
                  'prefill_tokens':prefill_tokens if prefill_tokens is not None else 0,
                  'prefill_seconds':prefill_seconds if prefill_seconds is not None else 0,
                  'prefill_position':prefill_position,
                  'prefill_tps':prefill_tps,'prefill_pct':prefill_pct,
                  'cache_tokens':cache_tokens,
                  'kept_tokens':kept_tokens,'decode_seconds':decode_seconds if decode_seconds is not None else 0,
                  'active_decode_tps':active_decode_tps,'native_chunk_tps':chunk_tps}
            jobs.append(item)
            by_owner.setdefault(owner,[]).append(item)
    for metric in service.get('request_metrics', {}).values():
        if metric.get('instance') in paused_owners:
            continue
        live = metric['live']
        phase = live['phase']
        decode_seconds = _num(metric.get('native_decode_seconds'))
        count = _num(live.get('generated_tokens'))
        req_prompt = _num(live.get('prompt_tokens'))
        req_prefill = _num(live.get('prefill_tokens'))
        req_cache = _num(live.get('cache_tokens'))
        req_pos = ((req_cache or 0) + (req_prefill or 0)) if (req_cache or req_prefill) else None
        if req_pos is not None and req_prompt and req_prompt > 0:
            req_pos = min(req_prompt, req_pos)
        req_pct = min(100.0, (req_pos / req_prompt) * 100.0) if (req_prompt and req_prompt > 0 and req_pos is not None) else None
        req_psec = _num(metric.get('prefill_seconds'))
        req_ptps = _num(live.get('prefill_tps')) or (req_prefill / req_psec if req_prefill and req_psec and req_psec > 0 else None)
        req_owner = metric['instance']
        req_benched = req_owner in benched_owners
        if req_benched:
            req_reading = req_executing = req_decoding = False
        elif has_phase_authority and active_owner is not None:
            if active_owner == req_owner:
                req_executing = True
                req_reading = active_phase == 'prefill'
                req_decoding = active_phase == 'decode'
            else:
                req_reading = req_executing = req_decoding = False
        else:
            req_reading = phase == 'prefill'
            req_executing = phase != 'queued'
            req_decoding = phase == 'decode'
        item = {'instance': req_owner, 'prompt_tokens': live['prompt_tokens'],
                'queued_at': _num(live.get('queued_at')),
                'generated_tokens': live['generated_tokens'],
                'reading': req_reading,
                'executing': req_executing,
                'decoding': req_decoding,
                'benched': req_benched,
                'prefill_tokens': live['prefill_tokens'], 'prefill_seconds': req_psec,
                'prefill_position': req_pos, 'prefill_tps': req_ptps, 'prefill_pct': req_pct,
                'cache_tokens': live['cache_tokens'],
                'kept_tokens': None, 'decode_seconds': decode_seconds,
                'active_decode_tps': count/decode_seconds if count and decode_seconds else None,
                'native_chunk_tps': None, 'updated_at':live.get('updated_at')}
        jobs.append(item)
        by_owner.setdefault(metric['instance'], []).append(item)
    cached_perf=service.get('instance_performance') or {}
    usage_cache=service.get('instance_usage') or {}
    instances={}
    for owner in sorted(set(by_owner)|set(k for k in cached_perf if isinstance(k,str) and k)
                        |set(k for k in usage_cache if isinstance(k,str) and k)):
        owner_jobs=by_owner.get(owner,[])
        perf=cached_perf.get(owner) if isinstance(cached_perf.get(owner),dict) else {}
        usage=usage_cache.get(owner) if isinstance(usage_cache.get(owner),dict) else {}
        active=bool(owner_jobs)
        queued=sum(not j.get('executing', bool(j['prompt_tokens'])) for j in owner_jobs)
        running=len(owner_jobs)-queued
        reading=sum(bool(j['reading']) for j in owner_jobs)
        prompt_tokens=_sum_opt(j['prompt_tokens'] for j in owner_jobs) if active else None
        generated_tokens=_sum_opt(j['generated_tokens'] for j in owner_jobs) if running else None
        prefill_tokens=_sum_opt(j['prefill_tokens'] for j in owner_jobs if (j['prefill_tokens'] or 0)>0) if active else None
        prefill_seconds=_sum_opt(j['prefill_seconds'] for j in owner_jobs if (j.get('prefill_seconds') or 0)>0) if active else None
        prefill_position=_sum_opt(j['prefill_position'] for j in owner_jobs if j.get('prefill_position') is not None) if active else None
        prefill_rates=[j['prefill_tps'] for j in owner_jobs if j.get('prefill_tps') is not None]
        prefill_tps=prefill_rates[-1] if prefill_rates else (prefill_tokens/prefill_seconds if prefill_tokens and prefill_seconds and prefill_seconds>0 else None)
        prefill_pct=min(100.0,(prefill_position/prompt_tokens)*100.0) if (prompt_tokens and prompt_tokens>0 and prefill_position is not None) else None
        cache_tokens=_sum_opt(j['cache_tokens'] for j in owner_jobs)
        kept_tokens=_sum_opt(j['kept_tokens'] for j in owner_jobs)
        decode_seconds=_sum_opt(j['decode_seconds'] for j in owner_jobs if (j['decode_seconds'] or 0)>0)
        active_decode_tps=(generated_tokens/decode_seconds) if (generated_tokens and decode_seconds and decode_seconds>0) else None
        chunk_rates=[j['native_chunk_tps'] for j in owner_jobs if j['native_chunk_tps'] is not None]
        instances[owner]={'active':active,'queued':queued,'running':running,'reading':reading,
                          'executing':running,
                          'decoding':sum(j.get('decoding',bool(j['generated_tokens']) and not j['reading']) for j in owner_jobs),
                          'prompt_tokens':prompt_tokens,'generated_tokens':generated_tokens,
                          'prefill_tokens':prefill_tokens,'prefill_seconds':prefill_seconds,
                          'prefill_position':prefill_position,'prefill_tps':prefill_tps,'prefill_pct':prefill_pct,
                          'cache_tokens':cache_tokens,'kept_tokens':kept_tokens,
                          'decode_seconds':decode_seconds,'active_decode_tps':active_decode_tps,
                          'native_chunk_tps':chunk_rates[-1] if chunk_rates else _num(perf.get('native_chunk_tps')),
                          'live_ewma_tps':_num(perf.get('live_ewma_tps')),
                          'last_cache_tokens':_num(perf.get('cache_tokens')),
                          'last_kept_tokens':_num(perf.get('kept_tokens')),
                          'last_prefill_tokens':_num(perf.get('prefill_tokens')),
                          'last_prompt_tokens':_num(usage.get('prompt_tokens')),
                          'last_total_tokens':_num(usage.get('total_tokens')),
                          'last_usage_at':_num(usage.get('at')),
                          # Retain the oldest live request's enqueue time so a
                          # later arrival or a telemetry poll cannot hide its wait.
                          'queued_at':min((j['queued_at'] for j in owner_jobs if j.get('queued_at') is not None),
                                          default=None),
                          'updated_at':max((j['updated_at'] for j in owner_jobs if j.get('updated_at') is not None),
                                           default=_num(perf.get('updated_at')))}
    all_local = {k: b for k, b in service['config']['backends'].items() if b.get('location') == 'local'}
    default_key = service['config'].get('default_backend') or 'local'
    primary = all_local.get(default_key) or all_local.get('local')
    # Authoritative active local model set: prefer the active default/local backend and any
    # distinct native step-mode engine; never surface an unused secondary configured alias
    # that disagrees with the active local model.
    local_backends = {}
    if primary and primary.get('model'):
        local_backends[primary['model']] = primary
    for b in all_local.values():
        if b.get('mode') == 'step' and b.get('model'):
            local_backends[b['model']] = b
    if not local_backends:
        local_backends = {b['model']: b for b in all_local.values() if b.get('model')}
    from . import control_socket as _control_socket
    weights={}
    unloaded_weights={}
    resident_models={}
    for name,b in local_backends.items():
        if b['mode']!='step':continue
        w=b.get('weights_bytes')
        weights[name]=w
        info={}
        is_resident=b.get('weights_resident') is True or _control_socket._WEIGHTS_RESIDENT.get(name) is True
        if not is_resident and name not in _control_socket._WEIGHTS_RESIDENT and b.get('url'):
            try:
                info=_control_socket.call({**b,'timeout':1},'info')
                is_resident=bool(info.get('weights_resident') is True)
                _control_socket._WEIGHTS_RESIDENT[name]=is_resident
            except Exception:
                info={}
        reserved_weight=_control_socket.reserved_weight_bytes(b,{**info,'weights_resident':is_resident})
        resident_models[name]=reserved_weight == 0
        if reserved_weight:
            unloaded_weights[name]=reserved_weight
    reserved=max((b.get('reserve_bytes',0) for b in service['config']['backends'].values() if b['location']=='local'),default=0)
    available=None
    try:
        available=_control_socket.available_bytes()
    except (OSError,ValueError,RuntimeError):pass
    perf_state=service.get('native_performance',{})
    tracker_snap=service['perf_tracker'].snapshot() if 'perf_tracker' in service else {}
    admission_pools={pool_name:pool.status() for pool_name,pool in service.get('admission_pools',{}).items()}
    snapshot_mgr=service.get('snapshot_manager')
    meter=service.get('throughput')
    return {'sampled_at':time.time(),'scheduler':settings(service),'instances':instances,
        'throughput':meter.rates() if meter is not None else None,
        'background':service['background'].snapshot() if 'background' in service else None,
        'admission':{'pools':admission_pools,'snapshots':snapshot_mgr.telemetry() if snapshot_mgr is not None else None,
                     'local_agents': service.get('local_agents_status') or {}},
        'generation':{'available':True,'native_chunk_tps':perf_state.get('native_chunk_tps'),
            'native_chunk_label':'Last completed native chunk','live_ewma_tps':perf_state.get('generation_tps'),
            'live_ewma_label':'Runtime native-chunk EWMA',
            'uncached_prefill_tps':tracker_snap.get('uncached_prefill_tps'),
            'mtp_acceptance_pct':tracker_snap.get('mtp_acceptance_pct'),
            'last_switch':tracker_snap.get('last_switch'),
            'queued':sum(not j.get('executing',bool(j['prompt_tokens'])) for j in jobs),
            'running':sum(j.get('executing',bool(j['prompt_tokens'])) for j in jobs),
            'prompt_tokens':_sum_opt(j['prompt_tokens'] for j in jobs),
            'generated_tokens':_sum_opt(j['generated_tokens'] for j in jobs)},
        'memory':{'available':available is not None,'headroom_bytes':None if available is None else available-sum(v or 0 for v in unloaded_weights.values())-reserved,
            'server_used_bytes':None,'server_limit_bytes':None,
            'models':[{'id':name,'weights_bytes':weights.get(name),'memory_bytes':None,
                       'weights_reclaimable':(False if resident_models.get(name) else True) if b['mode']=='step' else None,
                       'source':'native' if b['mode']=='step' else 'configured'} for name,b in local_backends.items()],
            'accounting':'OS MemAvailable minus model weights still counted as reclaimable and host reserve; resident or locked weights are already reflected in MemAvailable.'},
        'requests':jobs}
