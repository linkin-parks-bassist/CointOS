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
        self._listeners = set()

    def _notify(self, listeners):
        for loop, event in listeners:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass  # the listener's loop has closed

    def record(self, owner, tokens, at=None):
        if not isinstance(owner, str) or not owner or type(tokens) is not int or tokens <= 0:
            return
        at = self.clock() if at is None else at
        with self._lock:
            value, then = self._acc.get(owner, (0.0, at))
            self._acc[owner] = (value * math.exp(-max(0.0, at - then) / self.tau) + tokens, max(at, then))
            self._prefill_progress.pop(owner, None)
            listeners = list(self._listeners)
        self._notify(listeners)

    def record_prefill(self, owner, tokens, *, position=None, total=None, at=None):
        if not isinstance(owner, str) or not owner or type(tokens) is not int or tokens <= 0:
            return
        at = self.clock() if at is None else at
        with self._lock:
            value, then = self._prefill_acc.get(owner, (0.0, at))
            self._prefill_acc[owner] = (value * math.exp(-max(0.0, at - then) / self.tau) + tokens, max(at, then))
            if isinstance(position, (int, float)) and isinstance(total, (int, float)) and total > 0:
                self._prefill_progress[owner] = {'position': int(min(position, total)), 'total': int(total)}
            listeners = list(self._listeners)
        self._notify(listeners)

    def state(self, now=None):
        """Continuous wall-time 1-pole EMA accumulators; readers decay them smoothly to any wall time."""
        now = self.clock() if now is None else now
        with self._lock:
            for owner, (value, then) in list(self._acc.items()):
                if value * math.exp(-max(0.0, now - then) / self.tau) < _PRUNE_TOKENS:
                    del self._acc[owner]
            for owner, (value, then) in list(self._prefill_acc.items()):
                if value * math.exp(-max(0.0, now - then) / self.tau) < _PRUNE_TOKENS:
                    del self._prefill_acc[owner]
                    self._prefill_progress.pop(owner, None)
            items = dict(self._acc)
            pf_items = dict(self._prefill_acc)
            pf_prog = dict(self._prefill_progress)
        out = {
            'tau_seconds': self.tau,
            'now': now,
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
        """Return an asyncio.Event set whenever any accumulator changes."""
        entry = (asyncio.get_running_loop(), asyncio.Event())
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


def observe_prefill(tokens, *, position=None, total=None):
    """Called by native transports as each prefill chunk completes."""
    sink = _sink.get()
    if sink is not None:
        sink[0].record_prefill(sink[1], tokens, position=position, total=total)
