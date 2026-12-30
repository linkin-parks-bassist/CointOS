"""Numeric inference timings and usage; model text exists only in a transient parser buffer."""
from collections import Counter, defaultdict
import contextlib
import json
import math
from pathlib import Path
import time

from . import store

TOKENS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens')


def _number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _integer(value):
    return value if type(value) is int and value >= 0 else None


def _summary(raw):
    """Whitelist persisted fields, including when reading older or externally written records."""
    result = {key: raw.get(key) if isinstance(raw.get(key), str) else None
              for key in ('id', 'instance', 'backend', 'state', 'cache_identity')}
    result['state'] = result['state'] or 'unknown'
    result['location'] = raw.get('location') if raw.get('location') in ('local', 'hosted') else None
    result.update({key: _integer(raw.get(key)) for key in TOKENS})
    result.update({key: _number(raw.get(key)) for key in
                   ('wall_seconds', 'first_output_seconds', 'recorded_at','native_decode_seconds','native_prefill_seconds')})
    if isinstance(raw.get('step_seconds'),dict):
        result['step_seconds'] = {k: _number(v) for k,v in raw['step_seconds'].items()
            if k in ('dispatch','info','residents','render','tokenize','select','restore','save','prefill','think','release_residents')}
    result['native_decode_tokens']=_integer(raw.get('native_decode_tokens'))
    result['native_prefill_tokens']=_integer(raw.get('native_prefill_tokens'))
    seconds=result['native_decode_seconds'];count=result['native_decode_tokens']
    result['native_decode_tps']=count/seconds if count is not None and seconds else None
    seconds = result['native_prefill_seconds']
    count = result['native_prefill_tokens']
    result['prefill_tps'] = count / seconds if count is not None and seconds else None
    prompt, cached = result['prompt_tokens'], result['cached_tokens']
    result['cache_reuse_ratio'] = cached / prompt if cached is not None and prompt else None
    # Generation speed of this one request: native decode timing when the local runtime reports it,
    # otherwise output tokens over the time after the first output token (excludes queueing and prefill).
    output, wall, first = result['completion_tokens'], result['wall_seconds'], result['first_output_seconds']
    if result['state'] != 'complete':
        result['generation_tps'] = None
    elif result['native_decode_tps'] is not None:
        result['generation_tps'] = result['native_decode_tps']
    elif output and wall is not None and first is not None and wall > first:
        result['generation_tps'] = output / (wall - first)
    else:
        result['generation_tps'] = None
    return result


def new(inference_id=None, instance=None, backend=None, location=None, *, cache_identity=None):
    return {'id': inference_id, 'instance': instance, 'backend': backend, 'location': location,
            'cache_identity': cache_identity,
            'first_output_seconds': None, 'usage': dict.fromkeys(TOKENS), '_buffer': bytearray(),
            'live': {'phase': 'queued', 'queued_at': time.time(), 'stream_tokens': 0, 'generated_tokens': None,
                     'prompt_tokens': None, 'prefill_tokens': None, 'cache_tokens': None}}


def _payload(metric, raw, elapsed):
    try:
        message = json.loads(raw)
    except (ValueError, UnicodeError):
        return False
    if not isinstance(message, dict):
        return True

    live = metric['live']
    choices = message.get('choices')
    streaming = isinstance(choices, list) and any(
        isinstance(c, dict) and isinstance(c.get('delta'), dict)
        and c.get('finish_reason') is None for c in choices)
    stream_id = message.get('id')
    if streaming and isinstance(stream_id, str) and stream_id != metric.get('_timing_stream_id'):
        metric['_timing_stream_id'] = stream_id
        metric['_timing_stream_base'] = live['stream_tokens']
    progress = message.get('prompt_progress')
    if isinstance(progress, dict):
        live['phase'] = 'prefill'
        metric['_prefill_ms'] = _number(progress.get('time_ms'))
        for target, source in (('prompt_tokens', 'total'), ('cache_tokens', 'cache'),
                               ('prefill_tokens', 'processed')):
            value = _integer(progress.get(source))
            if value is not None:
                live[target] = value
        if live['prefill_tokens'] is not None and live['cache_tokens'] is not None:
            live['prefill_tokens'] = max(0, live['prefill_tokens'] - live['cache_tokens'])
    timings = message.get('timings')
    has_timing_predicted = isinstance(timings, dict) and _integer(timings.get('predicted_n')) is not None
    if has_timing_predicted and streaming:
        metric['_has_exact_stream_tokens'] = True
    choices = message.get('choices')
    for choice in choices if isinstance(choices, list) else []:
        if not isinstance(choice, dict):
            continue
        part = choice.get('delta') or choice.get('message') or {}
        has_output = isinstance(part, dict) and any(part.get(key) for key in
                ('content', 'reasoning', 'reasoning_content', 'tool_calls'))
        if has_output:
            live['phase'] = 'decode'
        logprobs = choice.get('logprobs')
        content = logprobs.get('content') if isinstance(logprobs, dict) else None
        if isinstance(content, list) and content:
            metric['_has_exact_stream_tokens'] = True
            live['stream_tokens'] += len(content)
            live['generated_tokens'] = live['stream_tokens']
            live['phase'] = 'decode'
        elif streaming and has_output and not metric.get('_has_exact_stream_tokens') and not has_timing_predicted:
            live['stream_tokens'] += 1
            live['generated_tokens'] = live['stream_tokens']
    if isinstance(progress, dict) or live['phase'] == 'decode':
        live['updated_at'] = time.time()

    if metric['first_output_seconds'] is None:
        choices = message.get('choices') or []
        for choice in choices if isinstance(choices, list) else []:
            if not isinstance(choice, dict):
                continue
            for key in ('delta', 'message'):
                part = choice.get(key)
                if isinstance(part, dict) and any(part.get(field) for field in
                        ('content', 'reasoning', 'reasoning_content', 'tool_calls')):
                    metric['first_output_seconds'] = elapsed
                    break

    usage = message.get('usage')
    timings=message.get('timings')
    if isinstance(timings,dict):
        metric['native_decode_tokens']=_integer(timings.get('predicted_n'))
        metric['native_prefill_tokens']=_integer(timings.get('prompt_n'))
        for target,source in [('native_decode_seconds','predicted_ms'),('native_prefill_seconds','prompt_ms')]:
            value=_number(timings.get(source))
            if value is not None:metric[target]=value/1000
        value = _integer(timings.get('predicted_n'))
        if value is not None:
            live['generated_tokens'] = value
            if streaming:
                # Per-token timings work with tools where logprobs do not.
                # Cumulative counters cover multi-token/speculative chunks;
                # max prevents overlap with logprobs or repeated receipts.
                live['stream_tokens'] = max(live['stream_tokens'],
                    metric.get('_timing_stream_base', 0) + value)
    if not isinstance(usage, dict):
        return True
    for key in TOKENS[:-1]:
        value = _integer(usage.get(key))
        if value is not None:
            metric['usage'][key] = value
            if key == 'prompt_tokens':live['prompt_tokens'] = value
            if key == 'completion_tokens':live['generated_tokens'] = value
    details = usage.get('prompt_tokens_details') or {}
    cached = details.get('cached_tokens') if isinstance(details, dict) else None
    for value in (cached, usage.get('cached_prompt_tokens'), usage.get('cache_read_tokens')):
        value = _integer(value)
        if value is not None:
            metric['usage']['cached_tokens'] = value
            break
    return True


def observe(metric, chunk, elapsed_seconds):
    """Consume complete SSE lines or nonstream JSON, retaining only unfinished bytes."""
    elapsed = _number(elapsed_seconds)
    if elapsed is None:
        raise ValueError('elapsed_seconds must be finite and nonnegative')
    if chunk is None:
        return metric
    if isinstance(chunk, str):
        chunk = chunk.encode()
    buffer = metric['_buffer']
    buffer.extend(chunk)
    while b'\n' in buffer:
        line, _, remaining = buffer.partition(b'\n')
        buffer[:] = remaining
        if line.startswith(b'data:'):
            _payload(metric, line[5:].strip(), elapsed)
        elif line.lstrip().startswith(b'{'):
            _payload(metric, line, elapsed)
    if buffer.lstrip().startswith(b'{') and _payload(metric, bytes(buffer), elapsed):
        buffer.clear()
    return metric


def finish(metric, elapsed_seconds, state):
    wall = _number(elapsed_seconds)
    if wall is None:
        raise ValueError('elapsed_seconds must be finite and nonnegative')
    observe(metric, b'\n', wall)
    metric['_buffer'].clear()
    return _summary({**metric, **metric['usage'], 'wall_seconds': wall,
                     'state': state, 'recorded_at': time.time()})


def _average(items, key):
    values = [item[key] for item in items if item[key] is not None]
    return sum(values) / len(values) if values else None


def _phase_rates(items, backend):
    rates = dict.fromkeys(('prefill_tps', 'generation_tps'))
    completed = sorted((item for item in items if item['state'] == 'complete' and item['backend'] == backend),
                       key=lambda item: item['recorded_at'] or 0)
    for item in completed:
        for key, previous in rates.items():
            sample = item[key]
            if sample is not None and sample > 0:
                rates[key] = sample if previous is None else 0.25 * sample + 0.75 * previous
    return {key + '_ewma': value for key, value in rates.items()}


def _aggregate(items):
    states = Counter(item['state'] for item in items)
    latest = max(items, key=lambda item: item['recorded_at'] or 0, default={})
    with_usage = [item for item in items if any(item[key] is not None for key in TOKENS)]
    latest_usage = max(with_usage, key=lambda item: item['recorded_at'] or 0, default={})
    totals = {}
    for key in TOKENS:
        values = [item[key] for item in items if item[key] is not None]
        totals[key] = sum(values) if values else None
    paired = [item for item in items if item['prompt_tokens'] and item['cached_tokens'] is not None]
    return {
        'requests': len(items),
        'completed': states['complete'], 'failed': states['failed'],
        'uncertain': states['uncertain'], 'queued': states['queued'], 'states': dict(states),
        'tokens': {'total': totals, 'latest': {key: latest_usage.get(key) for key in TOKENS}},
        'cache_reuse_ratio': (sum(item['cached_tokens'] for item in paired) /
                              sum(item['prompt_tokens'] for item in paired)) if paired else None,
        'wall_seconds_avg': _average(items, 'wall_seconds'),
        'first_output_seconds_avg': _average(items, 'first_output_seconds'),
        **_phase_rates(items, latest.get('backend')),
        'generation_tps_avg': _average(items, 'generation_tps'),
        'backend': latest.get('backend'), 'location': latest.get('location'),
    }


_SNAPSHOT_CACHE = {}


def _stat_key(path):
    try:
        st = path.stat()
        wal = path.with_name(path.name + '-wal')
        wst = wal.stat() if wal.exists() else None
        return (st.st_ino, st.st_mtime_ns, st.st_size,
                (wst.st_mtime_ns, wst.st_size) if wst else None)
    except OSError:
        return None


def snapshot(root):
    """Read metric records incrementally; transcripts, inputs and raw output events are never queried."""
    db_path = Path(root).expanduser() / 'state.sqlite3'
    records = []
    if db_path.is_file():
        cache_key = str(db_path.resolve())
        stat_key = _stat_key(db_path)
        cached = _SNAPSHOT_CACHE.get(cache_key)
        if cached is not None and stat_key is not None and cached['stat'] == stat_key:
            return cached['result']
        with contextlib.closing(store.reader(root)) as db:
            count, max_rowid = db.execute(
                "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM records WHERE kind='metrics'"
            ).fetchone()
            if (cached is not None and cached['ino'] == (stat_key[0] if stat_key else None)
                    and count == cached['count'] and max_rowid == cached['max_rowid']):
                cached['stat'] = stat_key
                return cached['result']
            if (cached is not None and cached['ino'] == (stat_key[0] if stat_key else None)
                    and count > cached['count'] and max_rowid > cached['max_rowid']):
                rows = db.execute(
                    "SELECT body FROM records WHERE kind='metrics' AND rowid > ? ORDER BY rowid",
                    (cached['max_rowid'],),
                )
                import json as _json
                new_records = []
                for row in rows:
                    raw = _json.loads(row['body'])
                    if isinstance(raw, dict):
                        new_records.append(_summary(raw))
                records = cached['records'] + new_records
            else:
                records = [_summary(raw) for raw in store.all_records(db, 'metrics') if isinstance(raw, dict)]
        groups = defaultdict(list)
        for item in records:
            groups[item['instance'] or 'unknown'].append(item)
        totals = _aggregate(records)
        totals.pop('backend')
        totals.pop('location')
        for key in ('prefill_tps_ewma', 'generation_tps_ewma', 'generation_tps_avg'):
            totals.pop(key)
        result = {'totals': totals, 'instances': {
            ident: {'instance': ident, **_aggregate(items)} for ident, items in sorted(groups.items())}}
        _SNAPSHOT_CACHE[cache_key] = {
            'stat': stat_key,
            'ino': stat_key[0] if stat_key else None,
            'count': count,
            'max_rowid': max_rowid,
            'records': records,
            'result': result,
        }
        return result
    totals = _aggregate(records)
    totals.pop('backend')
    totals.pop('location')
    # A speed averaged across local and hosted agents means nothing; speed is reported per agent.
    for key in ('prefill_tps_ewma', 'generation_tps_ewma', 'generation_tps_avg'):
        totals.pop(key)
    return {'totals': totals, 'instances': {}}
