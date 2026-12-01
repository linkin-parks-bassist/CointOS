"""Active-time EWMA performance telemetry for generation, prefill, and context switches."""
from __future__ import annotations

import math


class PerformanceTracker:
    """10-second active-time EWMA tracker for inference throughput and switch timings."""

    def __init__(self, tau_seconds: float = 10.0):
        tau = float(tau_seconds)
        if not math.isfinite(tau) or tau <= 0:
            raise ValueError(f'tau_seconds must be positive and finite, got {tau_seconds!r}')
        self.tau_seconds = tau

        self._generation_tps: float | None = None
        self._mtp_acceptance_pct: float | None = None
        self._uncached_prefill_tps: float | None = None
        self._last_switch: dict | None = None

        self._generation_samples = 0
        self._prefill_samples = 0
        self._switch_count = 0

        self._generation_tokens = 0
        self._generation_seconds = 0.0
        self._prefill_tokens = 0
        self._prefill_seconds = 0.0
        self._draft_tokens = 0
        self._draft_accepted = 0

    def _ewma(self, current: float | None, sample: float, dt_seconds: float) -> float:
        if current is None:
            return sample
        alpha = 1.0 - math.exp(-dt_seconds / self.tau_seconds)
        return alpha * sample + (1.0 - alpha) * current

    def record_generation(
        self,
        tokens: int,
        seconds: float,
        draft_tokens: int = 0,
        draft_accepted: int = 0,
    ) -> dict:
        """Update active-time EWMA for generation TPS and optional MTP acceptance rate."""
        dt = float(seconds)
        count = int(tokens)
        if not math.isfinite(dt) or dt <= 0 or count < 0:
            return self.snapshot()

        tps = count / dt
        self._generation_tps = self._ewma(self._generation_tps, tps, dt)
        self._generation_samples += 1
        self._generation_tokens += count
        self._generation_seconds += dt

        draft_n = int(draft_tokens)
        accepted_n = int(draft_accepted)
        if draft_n > 0 and accepted_n >= 0:
            pct = max(0.0, min(100.0, (accepted_n / draft_n) * 100.0))
            self._mtp_acceptance_pct = self._ewma(self._mtp_acceptance_pct, pct, dt)
            self._draft_tokens += draft_n
            self._draft_accepted += min(accepted_n, draft_n)

        return self.snapshot()

    def record_prefill(self, uncached_tokens: int, seconds: float) -> dict:
        """Update active-time EWMA for uncached prompt prefill TPS."""
        dt = float(seconds)
        count = int(uncached_tokens)
        if not math.isfinite(dt) or dt <= 0 or count < 0:
            return self.snapshot()

        tps = count / dt
        self._uncached_prefill_tps = self._ewma(self._uncached_prefill_tps, tps, dt)
        self._prefill_samples += 1
        self._prefill_tokens += count
        self._prefill_seconds += dt
        return self.snapshot()

    def record_switch(
        self,
        save_seconds: float = 0.0,
        transfer_seconds: float = 0.0,
        restore_seconds: float = 0.0,
        restore_tier: str = 'ram',
    ) -> dict:
        """Record the latest context-switch timing breakdown."""
        save_s = max(0.0, float(save_seconds))
        transfer_s = max(0.0, float(transfer_seconds))
        restore_s = max(0.0, float(restore_seconds))
        self._last_switch = {
            'save_seconds': save_s,
            'transfer_seconds': transfer_s,
            'restore_seconds': restore_s,
            'total_seconds': save_s + transfer_s + restore_s,
            'restore_tier': str(restore_tier),
        }
        self._switch_count += 1
        return self.snapshot()

    def snapshot(self) -> dict:
        """Return a clean JSON-serializable telemetry snapshot."""
        return {
            'tau_seconds': self.tau_seconds,
            'generation_tps': self._generation_tps,
            'mtp_acceptance_pct': self._mtp_acceptance_pct,
            'uncached_prefill_tps': self._uncached_prefill_tps,
            'last_switch': dict(self._last_switch) if self._last_switch is not None else None,
            'counts': {
                'generation_samples': self._generation_samples,
                'prefill_samples': self._prefill_samples,
                'switch_count': self._switch_count,
            },
            'totals': {
                'generation_tokens': self._generation_tokens,
                'generation_seconds': self._generation_seconds,
                'prefill_tokens': self._prefill_tokens,
                'prefill_seconds': self._prefill_seconds,
                'draft_tokens': self._draft_tokens,
                'draft_accepted': self._draft_accepted,
            },
        }
