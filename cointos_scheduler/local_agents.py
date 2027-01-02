"""Local agent admission policy: bounded pools, age/priority ordering, critical events.

Local agents are executions whose backend location is ``local``.  Admission
gates whole agent work (a turn and its consecutive model/tool calls), not just
individual inference requests.  Agents without a seat stay benched without
starting a worker turn; their native state is paused in memory rather than
spilled to disk.

Two configurable pools exist: the general pool and an exempt pool for agents
whose execution opts out with ``local_agent_exempt``.  Exempt agents do not
consume general seats.

Within a pool:
- event priority tiers (normal < high < critical) dominate standing priority;
- standing priority (with age-based waiting credit) orders the queue;
- a waiting agent may preempt an active agent when it is in a higher tier, or
  (outside the critical tier and after a minimum active dwell) when its base
  priority is sufficiently higher by the configured ratio;
- critical agents never preempt other critical agents; all-critical contention
  falls back to standing priority and age;
- an overload indicator (repeated pre-fill / low memory headroom) tightens the
  general pool cap as a backstop.

This module contains only plain data helpers and no storage or scheduler
imports.
"""
from __future__ import annotations

import math
import time


DEFAULT_GENERAL_CAP = 4
DEFAULT_EXEMPT_CAP = 3
DEFAULT_PREEMPT_RATIO = 2.0
DEFAULT_AGING_SECONDS = 300.0
DEFAULT_MIN_ACTIVE_SECONDS = 5.0
DEFAULT_OVERLOAD_CAP = 1
DEFAULT_OVERLOAD_WINDOW_SECONDS = 45.0
DEFAULT_OVERLOAD_PREFILL_RATIO = 0.6
DEFAULT_OVERLOAD_HOLD_SECONDS = 60.0
DEFAULT_MIN_HEADROOM_BYTES = 1024 ** 3
# Slow 1-pole continuous-time EMA for sustained prefill-hell escalation:
# tau = 260s reaches 90% step response in ~10 minutes (1 - exp(-600/260) = 0.90).
DEFAULT_SLOW_PREFILL_TAU_SECONDS = 260.0
DEFAULT_SLOW_PREFILL_MIN_WORK_SECONDS = 90.0
DEFAULT_SLOW_PREFILL_TRIGGER_RATIO = 0.60
DEFAULT_SLOW_PREFILL_RESET_RATIO = 0.40

EVENT_LEVELS = ('normal', 'high', 'critical')
EVENT_RANK = {'normal': 0, 'high': 1, 'critical': 2}

# Event tiers dominate ordinary standing priorities in numeric lottery and
# request-admission comparisons.  Ratios inside a tier stay proportional.
EVENT_MULTIPLIERS = {'normal': 1.0, 'high': 1_000.0, 'critical': 1_000_000.0}

# Instance fields owned by the scheduler's admission reconciliation.
ADMISSION_FIELDS = (
    'local_admission',
    'local_admission_active_at',
    'local_admission_queued_at',
    'local_admission_protected_until',
    'local_event_priority',
)

PENDING_REQUEST_STATES = ('queued', 'running', 'interrupted', 'failed')
TERMINAL_INSTANCE_STATES = ('paused', 'stopped', 'deleted', 'complete', 'exhausted', 'failed')


def normalize_event_priority(value):
    """Return a recognized event priority level, or ``'normal'`` when absent/unknown."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in EVENT_RANK:
            return candidate
    return 'normal'


def normalize_optional_event_priority(value):
    """Return a recognized level for an explicitly supplied value, else None."""
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in EVENT_RANK:
            return candidate
    return None


def effective_priority(priority, event_priority='normal'):
    """Numeric scheduling priority including the event tiers' dominance."""
    base = float(priority)
    level = normalize_event_priority(event_priority)
    return base * EVENT_MULTIPLIERS[level]


def highest_event_priority(requests):
    """Highest event priority among pending input requests for one agent."""
    level = 'normal'
    for request in requests or ():
        if not isinstance(request, dict):
            continue
        if request.get('state') not in PENDING_REQUEST_STATES:
            continue
        candidate = normalize_event_priority(request.get('event_priority'))
        if EVENT_RANK[candidate] > EVENT_RANK[level]:
            level = candidate
    return level


def pending_work(instance, requests, *, pool_owners=(), now=None, has_terminal=None):
    """Whether a local instance currently needs an agent seat."""
    if not isinstance(instance, dict):
        return False
    state = instance.get('state')
    if state in TERMINAL_INSTANCE_STATES or instance.get('exhausted'):
        return False
    ident = instance.get('id')
    if ident in pool_owners:
        return True
    if instance.get('active_request'):
        return True
    if any(request.get('state') in PENDING_REQUEST_STATES for request in requests or ()):
        return True
    if instance.get('lifetime') == 'job' and state == 'idle':
        # A freshly spawned job waits for its initial input and still owns a
        # seat request; once it completes its state becomes terminal.
        if has_terminal is not None:
            return not has_terminal
        if not any(request.get('state') in ('complete', 'cancelled') for request in requests or ()):
            return True
    return False


def waiting_priority(priority, waiting_since, now, aging_seconds):
    """Multiplicative age credit: the waiting priority doubles every aging window."""
    base = float(priority)
    if waiting_since is None:
        return base
    if not isinstance(waiting_since, (int, float)) or isinstance(waiting_since, bool) or not math.isfinite(waiting_since):
        return base
    if not isinstance(aging_seconds, (int, float)) or isinstance(aging_seconds, bool) or not math.isfinite(aging_seconds) or aging_seconds <= 0:
        return base
    waited = max(0.0, float(now) - float(waiting_since))
    return base * (1.0 + waited / float(aging_seconds))


def queue_order(record, now, aging_seconds):
    """Sort key for waiting candidates: event tier, aged priority, then oldest wait."""
    waiting_since = record.get('waiting_since')
    age_key = waiting_since if isinstance(waiting_since, (int, float)) and not isinstance(waiting_since, bool) else float('inf')
    return (
        -int(record.get('tier_rank', 0)),
        -waiting_priority(record.get('base_priority', 1), waiting_since, now, aging_seconds),
        age_key,
        str(record.get('id', '')),
    )


def wait_overdue(record, now, max_wait_seconds):
    """Whether a waiting record has reached the bounded admission wait."""
    waiting_since = record.get('waiting_since')
    if (isinstance(waiting_since, bool) or not isinstance(waiting_since, (int, float))
            or not math.isfinite(waiting_since)):
        return False
    if (isinstance(max_wait_seconds, bool) or not isinstance(max_wait_seconds, (int, float))
            or not math.isfinite(max_wait_seconds) or max_wait_seconds <= 0):
        return False
    return float(now) - float(waiting_since) >= float(max_wait_seconds)


def overdue_order(record):
    """Sort key for overdue waiters: oldest wait first, then id."""
    waiting_since = record.get('waiting_since')
    since = waiting_since if isinstance(waiting_since, (int, float)) and not isinstance(waiting_since, bool) else float('inf')
    return (since, str(record.get('id', '')))


def victim_order(record):
    """Sort key for choosing an active agent to bench (lowest value first)."""
    active_since = record.get('active_since')
    since = active_since if isinstance(active_since, (int, float)) and not isinstance(active_since, bool) else float('inf')
    return (
        int(record.get('tier_rank', 0)),
        float(record.get('base_priority', 1)),
        since,
        str(record.get('id', '')),
    )


def can_preempt(candidate, victim, *, now, preempt_ratio, min_active_seconds):
    """Whether a waiting candidate may displace an active victim.

    Critical-vs-critical never preempts: if every active agent is critical the
    newcomer waits under ordinary priority/age ordering.  Tier upgrades bypass
    the dwell guard; same-tier priority preemption requires the ratio and a
    minimum active dwell to avoid repeated kick-out/restore churn.
    """
    if victim.get('protected_until') is not None:
        return False
    candidate_tier = int(candidate.get('tier_rank', 0))
    victim_tier = int(victim.get('tier_rank', 0))
    if candidate_tier > victim_tier:
        return True
    if candidate_tier < victim_tier:
        return False
    if candidate_tier == EVENT_RANK['critical']:
        return False
    active_since = victim.get('active_since')
    if (isinstance(active_since, (int, float)) and not isinstance(active_since, bool)
            and min_active_seconds > 0 and now - active_since < min_active_seconds):
        return False
    candidate_priority = float(candidate.get('base_priority', 1))
    victim_priority = float(victim.get('base_priority', 1))
    if candidate_priority <= victim_priority:
        return False
    if not isinstance(preempt_ratio, (int, float)) or not math.isfinite(preempt_ratio) or preempt_ratio <= 0:
        preempt_ratio = 1.0
    return candidate_priority >= victim_priority * float(preempt_ratio)


def _finite_nonneg(value):
    return max(0.0, float(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def record_step(samples, *, now, owner, seconds, prefill, generated, cache_reset=False, window_seconds=60.0,
                prefill_seconds=None, decode_seconds=None):
    """Record one bounded inference step or HTTP request for overload detection (in-place helper)."""
    if not isinstance(samples, list):
        return
    prefill = max(0, int(prefill or 0))
    generated = max(0, int(generated or 0))
    seconds = _finite_nonneg(seconds) or 0.0
    pf_s = _finite_nonneg(prefill_seconds)
    dec_s = _finite_nonneg(decode_seconds)
    if seconds <= 0 and not pf_s and not dec_s and not prefill and not generated and not cache_reset:
        return
    entry = {
        'at': float(now),
        'owner': owner,
        'seconds': seconds,
        'prefill': prefill,
        'generated': generated,
        'cache_reset': bool(cache_reset),
    }
    if pf_s is not None:
        entry['prefill_seconds'] = pf_s
    if dec_s is not None:
        entry['decode_seconds'] = dec_s
    samples.append(entry)
    horizon = float(now) - max(float(window_seconds), 1.0) * 2.0
    while samples and samples[0].get('at', 0) < horizon:
        samples.pop(0)
    limit = 4096
    if len(samples) > limit:
        del samples[:len(samples) - limit]


def prefill_grind(samples, *, now, window_seconds, prefill_ratio, minimum_seconds=2.0, minimum_events=2):
    """Detect repeated/predominantly-prefill execution in recent step or request samples."""
    horizon = float(now) - float(window_seconds)
    recent = [item for item in samples or () if isinstance(item, dict) and item.get('at', 0) >= horizon]
    if not recent:
        return False, {}
    prefill_seconds = 0.0
    decode_seconds = 0.0
    prefill_events = 0
    owners = set()
    for item in recent:
        pf_s = item.get('prefill_seconds')
        dec_s = item.get('decode_seconds')
        if pf_s is not None or dec_s is not None:
            pf_val = _finite_nonneg(pf_s) or 0.0
            dec_val = _finite_nonneg(dec_s) or 0.0
            if pf_val > 0 and (item.get('prefill') or item.get('cache_reset') or pf_val >= 1.0):
                prefill_seconds += pf_val
                prefill_events += 1
                owners.add(item.get('owner'))
            if dec_val > 0:
                decode_seconds += dec_val
            continue
        elapsed = float(item.get('seconds') or 0.0)
        if item.get('generated'):
            decode_seconds += elapsed
        elif item.get('prefill') or item.get('cache_reset'):
            prefill_seconds += elapsed
            prefill_events += 1
            owners.add(item.get('owner'))
    total = prefill_seconds + decode_seconds
    if total <= 0:
        return False, {}
    share = prefill_seconds / total
    overloaded = (
        prefill_seconds >= float(minimum_seconds)
        and prefill_events >= int(minimum_events)
        and share >= float(prefill_ratio)
    )
    return overloaded, {
        'prefill_seconds': prefill_seconds,
        'decode_seconds': decode_seconds,
        'prefill_share': share,
        'prefill_events': prefill_events,
        'owners': sorted(str(owner) for owner in owners if owner),
    }


def update_slow_prefill_ema(
    state,
    *,
    now,
    prefill_seconds=0.0,
    decode_seconds=0.0,
    tau_seconds=DEFAULT_SLOW_PREFILL_TAU_SECONDS,
    min_work_seconds=DEFAULT_SLOW_PREFILL_MIN_WORK_SECONDS,
    trigger_ratio=DEFAULT_SLOW_PREFILL_TRIGGER_RATIO,
):
    """Slow 1-pole wall-clock EMA of GPU prefill vs decode time.

    ``tau_seconds = 260`` reaches 90% step response in ~10 minutes.  Triggers
    immediately when ``work_s >= min_work_seconds`` and ``prefill_s / work_s >= trigger_ratio``,
    and remains latched until explicitly reset by the handling maintainer.
    """
    now = float(now)
    tau = max(1.0, float(tau_seconds))
    last_at = state.get('at')
    decay = math.exp(-max(0.0, now - float(last_at)) / tau) if isinstance(last_at, (int, float)) else 1.0
    pf_ema = float(state.get('prefill_s') or 0.0) * decay + max(0.0, float(prefill_seconds or 0.0))
    dec_ema = float(state.get('decode_s') or 0.0) * decay + max(0.0, float(decode_seconds or 0.0))
    work_s = pf_ema + dec_ema
    ratio = (pf_ema / work_s) if work_s > 0 else 0.0
    decode_to_prefill = (dec_ema / pf_ema) if pf_ema > 1e-6 else (99.0 if dec_ema > 0 else 0.0)
    latched = bool(state.get('latched'))
    newly_triggered = False
    if not latched and work_s >= float(min_work_seconds) and ratio >= float(trigger_ratio):
        latched = True
        state['triggered_at'] = now
        newly_triggered = True
    state['at'] = now
    state['prefill_s'] = pf_ema
    state['decode_s'] = dec_ema
    state['latched'] = latched
    snapshot = {
        'tau_seconds': tau,
        'prefill_s': round(pf_ema, 2),
        'decode_s': round(dec_ema, 2),
        'work_s': round(work_s, 2),
        'prefill_ratio': round(ratio, 3),
        'decode_to_prefill': round(decode_to_prefill, 2),
        'latched': latched,
        'triggered_at': state.get('triggered_at'),
    }
    return newly_triggered, snapshot


def reset_slow_prefill_ema(state, *, now=None):
    """Explicitly clear the latched prefill-hell alarm and zero accumulators."""
    now = time.time() if now is None else float(now)
    state.clear()
    state.update({'at': now, 'prefill_s': 0.0, 'decode_s': 0.0, 'latched': False, 'triggered_at': None})
    return dict(state)
