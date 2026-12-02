"""Fast, deterministic task classification from text and explicit hints."""
import re
from dataclasses import dataclass

PURPOSES = (
    'trivial',
    'quick',
    'swarm',
    'research',
    'build',
    'long_horizon',
    'high_complexity',
    'general',
)

# First match wins. Ordering puts the most specific purposes ahead of broad ones.
_PURPOSE_SIGNALS = (
    ('high_complexity', (
        'high complexity', 'high-complexity', 'complex', 'complicated', 'architecture',
        'architectural', 'algorithm', 'reasoning', 'hard problem', 'difficult problem',
        'deep analysis',
    )),
    ('long_horizon', (
        'long horizon', 'long-horizon', 'long running', 'long-running', 'long task',
        'long project', 'multi-step', 'multi step', 'multi-day', 'multi day', 'multi-hour',
        'multi hour', 'overnight', 'sustained', 'extended project', 'large project',
        'marathon', 'campaign',
    )),
    ('swarm', (
        'swarm', 'parallel agents', 'many agents', 'multiple agents', 'subagents', 'fan out',
        'fan-out', 'batch agents',
    )),
    ('research', (
        'research', 'investigate', 'investigation', 'compare', 'comparison', 'survey',
        'explore', 'exploration', 'analyze', 'analyse', 'analysis', 'evaluate', 'evaluation',
        'study', 'paper', 'literature', 'look up', 'find out',
    )),
    ('trivial', (
        'trivial', 'typo', 'one-liner', 'one liner', 'one word', 'no-op', 'tiny change',
        'rename', 'format', 'lint',
    )),
    ('quick', (
        'quick', 'fast', 'brief', 'short', 'simple', 'small', 'small task',
    )),
    ('build', (
        'build', 'implement', 'implementation', 'refactor', 'compile', 'debug', 'fix',
        'patch', 'feature', 'migrate', 'migration', 'write code', 'test suite', 'deploy',
        'port', 'code',
    )),
)

_TIME_SENSITIVE = (
    'urgent', 'asap', 'immediately', 'right now', 'deadline', 'time-sensitive',
    'time sensitive', 'hurry',
)

_PREFER_LOCAL = (
    'prefer local', 'local only', 'local-only', 'on-device', 'on device', 'offline',
    'no hosted', 'without hosted', 'keep it local', 'privacy', 'private data',
)

_PREFER_HOSTED = (
    'prefer hosted', 'use hosted', 'hosted only', 'hosted-only', 'cloud model',
)


@dataclass
class TaskProfile:
    purpose: str = 'general'
    needs_intelligence: bool = False
    time_sensitive: bool = False
    is_swarm: bool = False
    prefer_local: bool | None = None
    prefer_hosted: bool | None = None

    def to_dict(self):
        return {
            'purpose': self.purpose,
            'needs_intelligence': self.needs_intelligence,
            'time_sensitive': self.time_sensitive,
            'is_swarm': self.is_swarm,
            'prefer_local': self.prefer_local,
            'prefer_hosted': self.prefer_hosted,
        }


def _has(text, phrases):
    return any(re.search(rf'\b{re.escape(phrase)}\b', text) for phrase in phrases)


def _as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'high', 'on')
    return bool(value)


def classify_task(text='', title='', instructions='', hints=None):
    """Classify a task by keyword, then let explicit ``hints`` override the result."""
    haystack = ' '.join(part for part in (title, text) if part).lower()
    hints = hints or {}

    profile = TaskProfile()
    for purpose, signals in _PURPOSE_SIGNALS:
        if _has(haystack, signals):
            profile.purpose = purpose
            break

    if _has(haystack, _TIME_SENSITIVE):
        profile.time_sensitive = True
    if _has(haystack, _PREFER_LOCAL):
        profile.prefer_local = True
    elif _has(haystack, _PREFER_HOSTED):
        profile.prefer_local = False
        profile.prefer_hosted = True

    purpose_hint = hints.get('purpose')
    if purpose_hint:
        profile.purpose = str(purpose_hint).strip().lower()

    if 'needs_intelligence' in hints:
        profile.needs_intelligence = _as_bool(hints['needs_intelligence'])
    if 'intelligence' in hints:
        profile.needs_intelligence = _as_bool(hints['intelligence'])
    if 'complexity' in hints:
        complexity = str(hints['complexity']).strip().lower()
        if complexity == 'high':
            profile.needs_intelligence = True
            if not purpose_hint:
                profile.purpose = 'high_complexity'
        elif complexity == 'low' and 'needs_intelligence' not in hints and 'intelligence' not in hints:
            profile.needs_intelligence = False

    if 'time_sensitive' in hints:
        profile.time_sensitive = _as_bool(hints['time_sensitive'])
    elif 'urgent' in hints:
        profile.time_sensitive = _as_bool(hints['urgent'])

    if 'is_swarm' in hints:
        profile.is_swarm = _as_bool(hints['is_swarm'])
    elif 'swarm' in hints:
        profile.is_swarm = _as_bool(hints['swarm'])

    if 'prefer_local' in hints:
        value = hints['prefer_local']
        profile.prefer_local = None if value is None else _as_bool(value)

    if 'prefer_hosted' in hints:
        value = hints['prefer_hosted']
        profile.prefer_hosted = None if value is None else _as_bool(value)

    if profile.purpose == 'high_complexity':
        profile.needs_intelligence = True
    if profile.purpose == 'swarm':
        profile.is_swarm = True

    return profile
