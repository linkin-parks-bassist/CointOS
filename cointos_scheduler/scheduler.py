"""CointOS priority-lottery policy distilled into generic data/functions.

Every eligible contender is in one pool: each slice, contender n wins with
probability priority(n) / sum(priorities). No cumulative usage/debt. A
contender that has been continuously eligible without selection for
`max_wait_seconds` becomes overdue and is chosen ahead of the lottery, oldest
wait first, so every weight has a bounded maximum wait. Scheduling occurs only
between safe backend calls.

A contender that is still in its initial prefill (before its first decode
token) competes with a bounded boost: while decoding contenders exist, the
initial-prefill group's effective priorities are scaled to `max_prefill_share`
of the pool, so a large batch of prompt tokens is ingested quickly without
letting decoders stall. The flag is ignored unless it is exactly True.
"""
import math
import random


DEFAULT_MAX_WAIT_SECONDS = 60.0


def validate(priority):
    if isinstance(priority, bool) or not isinstance(priority, (float, int)) or not math.isfinite(priority) or priority <= 0:
        raise ValueError('priority must be a positive finite number')


def _wait_start(wait_since, identifier):
    if not isinstance(wait_since, dict):
        return None
    value = wait_since.get(identifier)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def pick(contenders, now, slice_seconds, holder=None, since=0, *, max_prefill_share=0.75,
         wait_since=None, max_wait_seconds=DEFAULT_MAX_WAIT_SECONDS):
    if slice_seconds <= 0:
        raise ValueError('slice_seconds must be positive')
    if isinstance(max_prefill_share, bool) or not isinstance(max_prefill_share, (int, float)) or not 0 < max_prefill_share < 1:
        raise ValueError('max_prefill_share must be between 0 and 1')
    if isinstance(max_wait_seconds, bool) or not isinstance(max_wait_seconds, (int, float)) or not math.isfinite(max_wait_seconds) or max_wait_seconds <= 0:
        raise ValueError('max_wait_seconds must be a positive finite number')
    eligible = [item for item in contenders if not item.get('paused')]
    for item in eligible:
        validate(item.get('priority', 1))
    if not eligible:
        return None
    overdue = []
    for item in eligible:
        start = _wait_start(wait_since, item['id'])
        if start is not None and now - start >= max_wait_seconds:
            overdue.append((start, str(item['id']), item))
    if overdue:
        return min(overdue, key=lambda entry: (entry[0], entry[1]))[2]['id']
    current = next((item for item in eligible if item['id'] == holder), None)
    if current and now - since < slice_seconds:
        return holder
    ranked = [(item, item.get('priority', 1)) for item in eligible]
    prefill = [(item, prio) for item, prio in ranked if item.get('initial_prefill') is True]
    decoding = [(item, prio) for item, prio in ranked if item.get('initial_prefill') is not True]
    if prefill and decoding:
        # Pin the two groups to max_prefill_share / (1 - max_prefill_share).
        # Decoders keep a guaranteed share even when prefill priorities dominate.
        factor = (max_prefill_share / (1 - max_prefill_share)) * (
            sum(prio for _, prio in decoding) / sum(prio for _, prio in prefill))
        ranked = [(item, prio * factor if item.get('initial_prefill') is True else prio)
                  for item, prio in ranked]
    slot = int(now // slice_seconds)
    return max(ranked, key=lambda pair: (
        random.Random(f"{pair[0].get('client',pair[0]['owner'])}:{slot}").random() ** (1 / pair[1]),
        pair[0]['id']))[0]['id']
