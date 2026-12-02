"""CointOS weighted-lottery policy distilled into generic data/functions.

Every eligible contender is in one pool: each slice, contender n wins with
probability weight(n) / sum(weights). Low-weight work has a nonzero chance,
not a bounded maximum wait. `priority` is accepted for compatibility and does not affect selection.
No cumulative usage/debt. Scheduling occurs only between safe backend calls.

A contender that is still in its initial prefill (before its first decode
token) competes with a bounded boost: while decoding contenders exist, the
initial-prefill group's effective weights are scaled to `max_prefill_share`
of the pool, so a large batch of prompt tokens is ingested quickly without
letting decoders stall. The flag is ignored unless it is exactly True.
"""
import math
import random


def validate(priority, weight):
    if type(priority) is not int or isinstance(weight, bool) or not isinstance(weight, (float, int)) or not math.isfinite(weight) or weight <= 0:
        raise ValueError('priority must be an integer and weight a positive finite number')


def pick(contenders, now, slice_seconds, holder=None, since=0, *, max_prefill_share=0.75):
    if slice_seconds <= 0:
        raise ValueError('slice_seconds must be positive')
    if isinstance(max_prefill_share, bool) or not isinstance(max_prefill_share, (int, float)) or not 0 < max_prefill_share < 1:
        raise ValueError('max_prefill_share must be between 0 and 1')
    eligible = [item for item in contenders if not item.get('paused')]
    for item in eligible:
        validate(item.get('priority', 0), item.get('weight', 1))
    if not eligible:
        return None
    current = next((item for item in eligible if item['id'] == holder), None)
    if current and now - since < slice_seconds:
        return holder
    weighted = [(item, item.get('weight', 1)) for item in eligible]
    prefill = [(item, weight) for item, weight in weighted if item.get('initial_prefill') is True]
    decoding = [(item, weight) for item, weight in weighted if item.get('initial_prefill') is not True]
    if prefill and decoding:
        # Pin the two groups to max_prefill_share / (1 - max_prefill_share).
        # Decoders keep a guaranteed share even when prefill weights dominate.
        factor = (max_prefill_share / (1 - max_prefill_share)) * (
            sum(weight for _, weight in decoding) / sum(weight for _, weight in prefill))
        weighted = [(item, weight * factor if item.get('initial_prefill') is True else weight)
                    for item, weight in weighted]
    slot = int(now // slice_seconds)
    return max(weighted, key=lambda pair: (
        random.Random(f"{pair[0].get('client',pair[0]['owner'])}:{slot}").random() ** (1 / pair[1]),
        pair[0]['id']))[0]['id']
