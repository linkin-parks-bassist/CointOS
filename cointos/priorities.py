"""Configured scheduling priorities for CointOS-created executions.

The scheduler runs one priority lottery over every contender: instance n wins a
slice with probability p(n) / sum(p), so nothing starves, and local admission
orders/preempts slots by the same priority value. CointOS assigns each
execution a class:

- ``identities``: persistent identities (coins). An identity definition's own
  ``priority`` overrides this class.
- ``interactive``: jobs spawned directly from an interactive (user-driven)
  session.
- ``ephemera``: jobs spawned directly by an identity, and scheduled jobs.

Deeper descendants inherit their parent job's priority, so a child of
interactive work stays interactive and a coin's grandchildren stay ephemeral.
An explicit ``configuration.priority`` at spawn still wins.
"""

import math

CLASSES = ('identities', 'interactive', 'ephemera')
DEFAULTS = {'identities': 1000, 'interactive': 100, 'ephemera': 2}


def _positive(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def validate(config):
    value = (config or {}).get('priorities', {})
    if not isinstance(value, dict) or set(value) - set(CLASSES):
        raise ValueError('priorities accepts only ' + ', '.join(CLASSES))
    for name, prio in value.items():
        if not _positive(prio):
            raise ValueError('priorities.' + name + ' must be a positive finite priority')
    return value


def for_class(config, name):
    return ((config or {}).get('priorities') or {}).get(name, DEFAULTS[name])


def identity(config, definition):
    return definition.get('priority', for_class(config, 'identities'))
