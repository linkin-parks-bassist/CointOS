"""Numeric runtime and host telemetry; inference belongs to the standalone runtime."""
import asyncio
import json
import math
from pathlib import Path
import time
from cointos_scheduler import client as runtime_client

_INSTANCE_NUMS=('queued','running','reading','executing','decoding','prompt_tokens','generated_tokens','prefill_tokens','last_total_tokens',
                'prefill_seconds','prefill_position','prefill_tps','prefill_pct',
                'cache_tokens','kept_tokens','decode_seconds','active_decode_tps','native_chunk_tps',
                'live_ewma_tps','last_cache_tokens','last_kept_tokens','last_prefill_tokens','updated_at')


def number(value, *, signed=False):
    return value if type(value) in (int, float) and math.isfinite(value) and (signed or value >= 0) else None


_DEFAULT_PROC = Path('/proc')
_DEFAULT_SYS = Path('/sys')
_HOST_CACHE = [0.0, None]
_HOST_CACHE_TTL = 0.5


def host(proc=_DEFAULT_PROC, sys=_DEFAULT_SYS):
    use_cache = proc == _DEFAULT_PROC and sys == _DEFAULT_SYS
    if use_cache:
        now = time.monotonic()
        if _HOST_CACHE[1] is not None and (now - _HOST_CACHE[0]) < _HOST_CACHE_TTL:
            return dict(_HOST_CACHE[1])
    values = {}
    try:
        for line in (proc / 'meminfo').read_text().splitlines():
            key, value = line.split(':', 1)
            if key in ('MemTotal', 'MemFree', 'MemAvailable', 'Buffers', 'Cached', 'SwapTotal', 'SwapFree'):
                values[key] = int(value.split()[0]) * 1024
    except (OSError, ValueError):pass
    result = {key: None for key in ('ram_total_bytes','ram_free_bytes','ram_available_bytes','ram_used_bytes',
              'ram_resident_bytes','ram_cached_bytes',
              'swap_total_bytes','swap_used_bytes','gpu_busy_percent','gpu_temp_c','gpu_power_w',
              'gpu_clock_mhz','vram_total_bytes','vram_used_bytes')}
    result['ram_accounting']='/proc/meminfo: ram_resident_bytes = MemTotal - MemFree (includes file-backed mmap model weights in page cache); ram_used_bytes = MemTotal - MemAvailable'
    result['gpu_memory_accounting']='VRAM counters exclude shared host/SVM allocations'
    result.update(
        ram_total_bytes=values.get('MemTotal'),
        ram_free_bytes=values.get('MemFree'),
        ram_available_bytes=values.get('MemAvailable'),
        swap_total_bytes=values.get('SwapTotal'),
    )
    if 'MemTotal' in values and 'MemAvailable' in values:
        result['ram_used_bytes']=max(0,values['MemTotal']-values['MemAvailable'])
    if 'MemTotal' in values and 'MemFree' in values:
        result['ram_resident_bytes']=max(0,values['MemTotal']-values['MemFree'])
    if 'Cached' in values or 'Buffers' in values:
        result['ram_cached_bytes']=values.get('Cached', 0) + values.get('Buffers', 0)
    if 'SwapTotal' in values and 'SwapFree' in values:result['swap_used_bytes']=max(0,values['SwapTotal']-values['SwapFree'])
    def read(path, scale=1):
        try:return number(float(path.read_text().strip()) / scale)
        except (OSError, ValueError):return None
    for device in sorted((sys/'class/drm').glob('card[0-9]*/device')):
        if not (device/'gpu_busy_percent').exists():continue
        result.update(gpu_busy_percent=read(device/'gpu_busy_percent'),
                      vram_total_bytes=read(device/'mem_info_vram_total'),vram_used_bytes=read(device/'mem_info_vram_used'))
        for sensors in sorted((device/'hwmon').glob('hwmon*')):
            for key, filename, scale in [('gpu_temp_c','temp1_input',1000),('gpu_power_w','power1_average',1000000),('gpu_clock_mhz','freq1_input',1000000)]:
                if result[key] is None:
                    result[key]=read(sensors/filename,scale)
                    if key=='gpu_power_w':
                        try:result['power_sensor_label']=(sensors/'power1_label').read_text().strip()
                        except OSError:result['power_sensor_label']='Hardware power'
        break
    if use_cache:
        _HOST_CACHE[0] = time.monotonic()
        _HOST_CACHE[1] = dict(result)
    return result



def runtime_call(service,action,body=None):
    return runtime_client.call(service['config']['scheduler_url'],service['runtime_token'],action,body,timeout=.8)


def scheduler_view(raw):
    raw=raw if isinstance(raw,dict) else {}
    return {**{key:number(raw.get(key)) for key in ('chunk_tokens','read_chunk_tokens','slice_seconds')},
            'available':raw.get('available') is True,'can_control':raw.get('can_control') is True}


def generation(raw):
    raw=raw if isinstance(raw,dict) else {}
    return {'available':raw.get('available') is True,
        **{key:number(raw.get(key)) for key in ('native_chunk_tps','live_ewma_tps','queued','running','prompt_tokens','generated_tokens')},
        'native_chunk_label':'Last completed native chunk','live_ewma_label':'Runtime native-chunk EWMA'}


def instances(raw):
    if not isinstance(raw,dict):return {}
    result={}
    for ident,item in raw.items():
        if not isinstance(ident,str) or not ident or not isinstance(item,dict):continue
        result[ident]={'active':item.get('active') is True,**{key:number(item.get(key)) for key in _INSTANCE_NUMS}}
    return result


def throughput(raw):
    """Wall-clock decode throughput: time-decayed streamed tokens per instance (cointos_scheduler/throughput.py)."""
    if not isinstance(raw,dict) or number(raw.get('tau_seconds')) is None:return None
    per=raw.get('instances') if isinstance(raw.get('instances'),dict) else {}
    return {'tau_seconds':number(raw.get('tau_seconds')),'total_tps':number(raw.get('total_tps')),
            'instances':{ident:number(rate) for ident,rate in per.items() if isinstance(ident,str) and ident and number(rate) is not None}}


def local_generation(rates):
    """GPU-wide decode tokens per wall-clock second; time-sliced agents share it rather than each adding their own speed."""
    if rates is None:return {'tps':None,'agents':0}
    return {'tps':rates['total_tps'],'agents':sum(rate>=0.05 for rate in rates['instances'].values())}


def memory(raw):
    raw=raw if isinstance(raw,dict) else {}
    return {'available':raw.get('available') is True,
        **{key:number(raw.get(key),signed=key=='headroom_bytes') for key in ('headroom_bytes','server_used_bytes','server_limit_bytes')},
        'models':[{key:item.get(key) for key in ('id','weights_bytes','memory_bytes','weights_reclaimable','source')}
                  for item in raw.get('models',[]) if isinstance(item,dict)],
        'accounting':'Runtime admission headroom; model weights and shared/SVM allocations differ from OS VRAM counters.'}


async def snapshot(service):
    cached=service.get('dashboard_telemetry')
    if cached and time.monotonic()-cached[0]<1:return cached[1]
    task=service.get('dashboard_telemetry_task')
    if task is None or task.done():
        async def collect():
            async def runtime():
                try:return await asyncio.to_thread(runtime_call,service,'telemetry')
                except Exception:return {}
            machine,raw=await asyncio.gather(asyncio.to_thread(host),runtime())
            raw=raw if isinstance(raw,dict) else {}
            agents=instances(raw.get('instances'))
            rates=throughput(raw.get('throughput'))
            view={'sampled_at':time.time(),'host':machine,'generation':generation(raw.get('generation')),
                  'memory':memory(raw.get('memory')),'scheduler':scheduler_view(raw.get('scheduler')),
                  'instances':agents,'throughput':rates,'local_generation':local_generation(rates)}
            service['dashboard_telemetry']=(time.monotonic(),view)
            return view
        task=service['dashboard_telemetry_task']=asyncio.create_task(collect())
    return await asyncio.shield(task)


async def set_scheduler(service,body):
    if not isinstance(body,dict) or not body or set(body)-{'chunk_tokens','read_chunk_tokens','slice_seconds'}:
        raise ValueError('scheduler accepts chunk_tokens, read_chunk_tokens and slice_seconds')
    for key,value in body.items():
        if number(value) is None or value<=0 or (key!='slice_seconds' and type(value) is not int):
            raise ValueError('scheduler values must be positive; token batches must be integers')
    try:result=await asyncio.to_thread(runtime_call,service,'scheduler',body)
    except Exception:raise ValueError('runtime scheduler update unavailable') from None
    service.pop('dashboard_telemetry',None)
    return scheduler_view(result)
