"""CointOS weighted-lottery policy distilled into generic data/functions.

No cumulative usage/debt. Scheduling occurs only between safe backend calls.
"""
import math
import random


def validate(priority, weight):
    if type(priority) is not int or isinstance(weight, bool) or not isinstance(weight, (float, int)) or not math.isfinite(weight) or weight <= 0:
        raise ValueError('priority must be an integer and weight a positive finite number')


def pick(contenders, now, slice_seconds, holder=None, since=0):
    if slice_seconds <= 0:
        raise ValueError('slice_seconds must be positive')
    eligible = [item for item in contenders if not item.get('paused')]
    for item in eligible:
        validate(item.get('priority', 0), item.get('weight', 1))
    if not eligible:
        return None
    top = min(item.get('priority', 0) for item in eligible)
    eligible = [item for item in eligible if item.get('priority', 0) == top]
    current = next((item for item in eligible if item['id'] == holder), None)
    if current and now - since < slice_seconds:
        return holder
    slot = int(now // slice_seconds)
    return max(eligible, key=lambda item: (
        random.Random(f"{item.get('client',item['owner'])}:{slot}").random() ** (1 / item.get('weight', 1)), item['id']))['id']
