"""Priority levels for durable events delivered into agent conversations.

Events carry an optional priority level: ``normal``, ``high`` or ``critical``.
Explicit levels may be published with a ``priority`` field.  Otherwise a
configurable CointOS ``event_priorities`` policy classifies streams, types,
publishers and operator-origin user messages (default ``critical``) so a
message from the operator can wake an agent ahead of background work.

Levels are a scheduler-facing scheduling hint; they do not change an agent's
persistent standing priority or grant authority.
"""
from __future__ import annotations

import math


LEVELS = ('normal', 'high', 'critical')
RANK = {'normal': 0, 'high': 1, 'critical': 2}
DEFAULT_USER_PRIORITY = 'critical'
DEFAULT_PRIORITY = 'normal'
_ALLOWED_CONFIG_KEYS = ('default', 'user', 'types', 'streams', 'publishers')


def normalize(value):
    """Normalize a recognized level string, tolerating surrounding whitespace/case."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in RANK:
            return candidate
    return None


def validate(config):
    policy = (config or {}).get('event_priorities')
    if policy is None:
        return None
    if not isinstance(policy, dict):
        raise ValueError('event_priorities must be an object')
    unknown = sorted(set(policy) - set(_ALLOWED_CONFIG_KEYS))
    if unknown:
        raise ValueError('event_priorities accepts only default, user, types, streams and publishers')
    for key in ('default', 'user'):
        if key in policy and normalize(policy[key]) is None:
            raise ValueError(f'event_priorities.{key} must be one of: ' + ', '.join(LEVELS))
    for key in ('types', 'streams', 'publishers'):
        mapping = policy.get(key)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            raise ValueError(f'event_priorities.{key} must be an object')
        for name, value in mapping.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f'event_priorities.{key} requires nonempty names')
            if normalize(value) is None:
                raise ValueError(f'event_priorities.{key}.{name} must be one of: ' + ', '.join(LEVELS))
    return policy


def is_user_message(event):
    """Whether an event is an operator/user message addressed into CointOS."""
    if not isinstance(event, dict):
        return False
    stream = event.get('stream')
    kind = event.get('type')
    publisher = event.get('publisher') or ''
    if kind == 'telegram.message' and stream and stream.startswith('telegram.') and publisher.startswith('source:'):
        payload = event.get('payload')
        return isinstance(payload, dict) and payload.get('route') == 'bound'
    if stream == 'agent.messages' and kind == 'message.sent':
        if publisher == 'dashboard':
            return True
        if isinstance(publisher, str) and publisher.startswith('mailbox:'):
            # Loopback operator chat mailbox projections.
            return publisher == 'mailbox:dashboard-chat'
    return False


def for_event(event, config, explicit=None):
    """Resolve the priority level for a delivered event.

    Precedence: explicit stored level, operator/user-message policy, then the
    configured stream/type/publisher maps and default.
    """
    level = normalize(explicit)
    if level is not None:
        return level
    policy = (config or {}).get('event_priorities')
    policy = policy if isinstance(policy, dict) else {}
    if is_user_message(event):
        return normalize(policy.get('user')) or DEFAULT_USER_PRIORITY
    for key, value in (
        ('streams', event.get('stream') if isinstance(event, dict) else None),
        ('types', event.get('type') if isinstance(event, dict) else None),
        ('publishers', event.get('publisher') if isinstance(event, dict) else None),
    ):
        mapping = policy.get(key)
        if isinstance(mapping, dict) and isinstance(value, str):
            resolved = normalize(mapping.get(value))
            if resolved is not None:
                return resolved
    return normalize(policy.get('default')) or DEFAULT_PRIORITY


def highest(levels):
    """Return the highest priority level in an iterable of levels."""
    rank = 0
    for value in levels or ():
        level = normalize(value)
        if level is not None and RANK[level] > rank:
            rank = RANK[level]
    return LEVELS[rank]
