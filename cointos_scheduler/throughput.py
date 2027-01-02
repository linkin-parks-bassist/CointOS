"""Wall-clock decode throughput as a time-decayed token count per instance.

Each streamed native token frame adds its token count to its instance's
accumulator, which decays as exp(-dt/tau) with wall-clock time. The rate is
accumulator/tau: a steady stream of r tokens/s settles at r*tau tokens, so
the rate settles at r. Instances that share the GPU in time slices therefore
sum to the GPU's real throughput instead of each claiming its full speed, and
the rate falls towards zero while nothing decodes without any update. Readers
evaluate the decay themselves from (tokens, at, tau), so idle periods need no
messages at all.
"""
import asyncio
import contextvars
import math
import threading
import time

DEFAULT_TAU_SECONDS = 3.0
_PRUNE_TOKENS = 1e-3

_sink = contextvars.ContextVar('cointos_scheduler_token_sink', default=None)


class Meter:
    def __init__(self, tau_seconds=DEFAULT_TAU_SECONDS, clock=time.time):
        if not (isinstance(tau_seconds, (int, float)) and not isinstance(tau_seconds, bool) and math.isfinite(tau_seconds) and tau_seconds > 0):
            import sys
            print(f'cointos_scheduler.throughput: ignoring unusable tau_seconds={tau_seconds!r}; using default {DEFAULT_TAU_SECONDS}', file=sys.stderr)
            tau_seconds = DEFAULT_TAU_SECONDS
        self.tau = float(tau_seconds)
        self.clock = clock
        self._lock = threading.Lock()
        self._acc = {}
        self._prefill_acc = {}
        self._prefill_progress = {}
        self._phases = {}
        self._listeners = set()
        self._readings = {}
        self._samples = {}
        self._live_prefill = None

    def _notify(self, listeners, *, phase_changed=False):
        for loop, event, urgent in listeners:
            try:
                if phase_changed:
                    loop.call_soon_threadsafe(urgent.set)
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass  # the listener's loop has closed

    def active_phase(self):
        """Return ``(owner, phase)`` for the single active GPU slice holder, or ``(None, None)``."""
        with self._lock:
            for owner, phase in self._phases.items():
                if phase in ('prefill', 'decode'):
                    return owner, phase
        return None, None

    def prefill_progress(self, owner):
        """Return ``{'position': int, 'total': int}`` for ``owner`` if prefilling, else ``None``."""
        with self._lock:
            prog = self._prefill_progress.get(owner)
            return dict(prog) if prog else None

    def set_phase(self, owner, phase):
        """Explicitly mark the single active GPU phase ('prefill', 'decode', or idle None)."""
        if not isinstance(owner, str) or not owner:
            return
        with self._lock:
            if phase in ('prefill', 'decode'):
                # Single-stream GPU: starting a slice for `owner` replaces any prior slice holder.
                if self._phases == {owner: phase}:
                    return
                self._phases.clear()
                self._phases[owner] = phase
                self._samples[phase] = (self.clock(), 0)
            else:
                if owner not in self._phases:
                    return
                self._phases.pop(owner, None)
            self._live_prefill = None
            listeners = list(self._listeners)
        self._notify(listeners, phase_changed=True)

    def prefill_sample(self, owner, rate):
        """Publish measured layer work without crediting uncommitted tokens."""
        if type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
            return
        with self._lock:
            if self._phases.get(owner) != 'prefill':
                return
            self._live_prefill = (owner, self.clock(), rate)
            listeners = list(self._listeners)
        self._notify(listeners)

    def _sample(self, phase, at, tokens, seconds=None):
        # Short token-count intervals for streaming transports. Native prefill
        # receipts supply the exact measured duration for their own suffix.
        key = phase + '_reading'
        if seconds:
            self._readings[key] = tokens / seconds
            self._samples.pop(phase, None)
            return
        start, count = self._samples.get(phase, (at, 0))
        if at - start >= 0.1:
            self._readings[key] = (count + tokens) / (at - start)
            self._samples[phase] = (at, 0)
        else:
            self._samples[phase] = (start, count + tokens)

    def record(self, owner, tokens, at=None):
        if not isinstance(owner, str) or not owner or type(tokens) is not int or tokens <= 0:
            return
        at = self.clock() if at is None else at
        with self._lock:
            self._sample("decode", at, tokens)
            value, then = self._acc.get(owner, (0.0, at))
            self._acc[owner] = (value * math.exp(-max(0.0, at - then) / self.tau) + tokens, max(at, then))
            phase_changed = self._phases.get(owner) != 'decode'
            self._phases.clear()
            self._phases[owner] = 'decode'
            self._prefill_progress.pop(owner, None)
            listeners = list(self._listeners)
        self._notify(listeners, phase_changed=phase_changed)

    def record_prefill(self, owner, tokens, *, seconds=None, position=None, total=None, at=None):
        if not isinstance(owner, str) or not owner or type(tokens) is not int or tokens <= 0:
            return
        at = self.clock() if at is None else at
        with self._lock:
            value, then = self._prefill_acc.get(owner, (0.0, at))
            decayed = value * math.exp(-max(0.0, at - then) / self.tau)
            if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and math.isfinite(seconds) and seconds > 0:
                self._sample("prefill", at, tokens, seconds)
            else:
                self._sample("prefill", at, tokens)
            next_val = decayed + tokens
            self._live_prefill = None
            self._prefill_acc[owner] = (next_val, max(at, then))
            phase_changed = self._phases.get(owner) != 'prefill'
            self._phases.clear()
            self._phases[owner] = 'prefill'
            if isinstance(position, (int, float)) and isinstance(total, (int, float)) and total > 0:
                self._prefill_progress[owner] = {'position': int(min(position, total)), 'total': int(total)}
            listeners = list(self._listeners)
        self._notify(listeners, phase_changed=phase_changed)

    def state(self, now=None):
        """Continuous wall-time 1-pole EMA accumulators + explicit running phase flags."""
        now = self.clock() if now is None else now
        with self._lock:
            for owner, (value, then) in list(self._acc.items()):
                if value * math.exp(-max(0.0, now - then) / self.tau) < _PRUNE_TOKENS:
                    del self._acc[owner]
            for owner, (value, then) in list(self._prefill_acc.items()):
                if value * math.exp(-max(0.0, now - then) / self.tau) < _PRUNE_TOKENS:
                    del self._prefill_acc[owner]
                    self._prefill_progress.pop(owner, None)
            readings = dict(self._readings)
            items = dict(self._acc)
            pf_items = dict(self._prefill_acc)
            pf_prog = dict(self._prefill_progress)
            if self._live_prefill is not None:
                owner, stamp, rate = self._live_prefill
                if self._phases.get(owner) == 'prefill':
                    readings['prefill_reading'] = rate
                    # Advance the stream timestamp while preserving the exact
                    # decayed total used by metrics until the receipt arrives.
                    value, then = pf_items.get(owner, (0.0, stamp))
                    pf_items[owner] = (value * math.exp(-max(0, stamp - then) / self.tau), stamp)
            decoding = any(p == 'decode' for p in self._phases.values())
            prefilling = any(p == 'prefill' for p in self._phases.values())
        decode_tps = sum(value * math.exp(-max(0.0, now - then) / self.tau) / self.tau for value, then in items.values())
        prefill_tps = sum(value * math.exp(-max(0.0, now - then) / self.tau) / self.tau for value, then in pf_items.values())
        out = {
            **readings,
            'tau_seconds': self.tau,
            'now': now,
            'decoding': decoding,
            'prefilling': prefilling,
            'decode_tps': round(decode_tps, 3),
            'prefill_tps': round(prefill_tps, 3),
            'instances': {owner: {'tokens': value, 'at': then} for owner, (value, then) in items.items()},
        }
        if pf_items:
            out['prefill'] = {
                owner: {'tokens': value, 'at': then, **(pf_prog.get(owner) or {})}
                for owner, (value, then) in pf_items.items()
            }
        return out

    def rates(self, now=None):
        state = self.state(now)
        now, tau = state['now'], state['tau_seconds']
        per = {owner: item['tokens'] * math.exp(-max(0.0, now - item['at']) / tau) / tau
               for owner, item in state['instances'].items()}
        pf_per = {}
        for owner, item in (state.get('prefill') or {}).items():
            rate = item['tokens'] * math.exp(-max(0.0, now - item['at']) / tau) / tau
            entry = {'tps': rate}
            if 'position' in item:
                entry['position'] = item['position']
            if 'total' in item:
                entry['total'] = item['total']
            pf_per[owner] = entry
        total_tps = sum(per.values())
        pf_total_tps = sum(v['tps'] for v in pf_per.values())
        return {
            'tau_seconds': tau,
            'total_tps': total_tps,
            'decode_tps': total_tps,
            'prefill_tps': pf_total_tps,
            'instances': per,
            'prefill_total_tps': pf_total_tps,
            'prefill': pf_per,
        }

    def listen(self):
        """Return the loop, change event and phase wakeup for one stream."""
        entry = (asyncio.get_running_loop(), asyncio.Event(), asyncio.Event())
        with self._lock:
            self._listeners.add(entry)
        return entry

    def unlisten(self, entry):
        with self._lock:
            self._listeners.discard(entry)


def bind(meter, owner):
    """Attribute streamed tokens in this context (and threads it starts) to owner."""
    return _sink.set((meter, owner) if meter is not None else None)


def unbind(token):
    _sink.reset(token)


def observe(tokens):
    """Called by native transports for each streamed token frame."""
    sink = _sink.get()
    if sink is not None:
        sink[0].record(sink[1], tokens)


def observe_prefill_sample(rate):
    sink = _sink.get()
    if sink is not None:
        sink[0].prefill_sample(sink[1], rate)


def observe_prefill(tokens, *, seconds=None, position=None, total=None):
    """Called by native transports as each prefill chunk completes."""
    sink = _sink.get()
    if sink is not None:
        sink[0].record_prefill(sink[1], tokens, seconds=seconds, position=position, total=total)


def phase(name):
    """Report explicit execution phase ('prefill', 'decode', or None) for the bound instance."""
    sink = _sink.get()
    if sink is not None:
        sink[0].set_phase(sink[1], name)
