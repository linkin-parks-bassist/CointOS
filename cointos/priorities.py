"""Configured scheduling priorities for CointOS-created executions.

The scheduler runs one weighted lottery over every contender: instance n wins a
slice with probability w(n) / sum(w), so nothing starves. A priority here is
that lottery weight. CointOS assigns each execution a class:

- ``identities``: persistent identities (coins). An identity definition's own
  ``weight`` overrides this class.
- ``interactive``: jobs spawned directly from an interactive (user-driven)
  session.
- ``ephemera``: jobs spawned directly by an identity, and scheduled jobs.

Deeper descendants inherit their parent job's weight, so a child of interactive
work stays interactive and a coin's grandchildren stay ephemeral. An explicit
``configuration.weight`` at spawn still wins.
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
    for name, weight in value.items():
        if not _positive(weight):
            raise ValueError('priorities.' + name + ' must be a positive finite lottery weight')
    return value


def weight(config, name):
    return ((config or {}).get('priorities') or {}).get(name, DEFAULTS[name])


def identity(config, definition):
    return definition.get('weight', weight(config, 'identities'))
