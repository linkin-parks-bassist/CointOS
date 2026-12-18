"""Random recurring timer active only while a client renews its lease."""
import random
from pathlib import Path


def poll(config, cursor, now):
    try:
        renewed = Path(config['lease']).stat().st_mtime
    except FileNotFoundError:
        return [], {}
    if now - renewed > config['ttl'] or renewed > now + 1:
        return [], {}
    state = cursor or {}
    due = state.get('next')
    if due is not None and due > now:
        return [], state
    following = now + random.uniform(config['minimum'], config['maximum'])
    if due is None:
        return [], {'next': following}
    event = {'type': 'timer.due', 'key': str(due),
             'payload': {'scheduled_at': due, 'text': config['message']}}
    return [event], {'next': following, 'last': now}
