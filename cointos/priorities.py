"""Configured scheduling priorities for CointOS-created executions.

The scheduler runs one priority lottery over every contender: instance n wins a
slice with probability p(n) / sum(p) before group adjustments, and local admission
orders/preempts slots by the same priority value. CointOS assigns each
execution a class:

- ``identities``: persistent identities (coins). An identity definition's own
  ``priority`` overrides this class.
- ``interactive``: jobs spawned directly from an interactive (user-driven)
  session.
- ``ephemera``: default for direct identity children and standalone scheduled
  jobs. ``children_by_identity`` and ``scheduled`` override it respectively.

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
    keys = (*CLASSES, 'scheduled', 'children_by_identity')
    if not isinstance(value, dict) or set(value) - set(keys):
        raise ValueError('priorities accepts only ' + ', '.join(keys))
    for name, prio in value.items():
        if name == 'children_by_identity':
            if not isinstance(prio, dict):
                raise ValueError('priorities.children_by_identity must be an object')
            for owner, priority in prio.items():
                if not isinstance(owner, str) or not owner.strip() or not _positive(priority):
                    raise ValueError('priorities.children_by_identity requires identity IDs and positive finite priorities')
            continue
        if not _positive(prio):
            raise ValueError('priorities.' + name + ' must be a positive finite priority')
    return value


def for_class(config, name):
    return ((config or {}).get('priorities') or {}).get(name, DEFAULTS[name])


def identity(config, definition):
    return definition.get('priority', for_class(config, 'identities'))


def scheduled(config):
    return (config or {}).get('priorities', {}).get('scheduled', for_class(config, 'ephemera'))


def child(config, parent):
    kind = parent.get('spawn_class')
    if kind == 'interactive':
        return for_class(config, kind)
    default = for_class(config, 'ephemera')
    if kind == 'ephemera':
        overrides = config.get('priorities', {}).get('children_by_identity', {})
        return overrides.get(parent.get('id'), default)
    return parent['definition'].get('priority', default)
