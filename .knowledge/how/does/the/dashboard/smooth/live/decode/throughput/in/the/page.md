---
status: green
revised_at: "2026-12-13T22:39:24+00:00"
---

**Standing rule: no inferred-zero values in charts.** Live dashboard charts plot only real observed samples; between updates the curve stops cleanly at the newest real sample and never interpolates, bucket-fills, or decays toward zero for time where no data arrived.

The scheduler's `cointos_scheduler/throughput.py` (`Meter`) maintains a continuous wall-time 1-pole EMA per channel (decode and prefill) and pushes state over `/telemetry/stream` whenever tokens arrive (coalesced to `THROUGHPUT_PUSH_INTERVAL`). `cointos/dashboard.py` relays those frames on `/dashboard/stream` with self-describing `decode_tps`, `prefill_tps`, per-instance `tps`, and `tokens_over_tau_window`.

In the browser (`cointos/dashboard.py`: `ingestChannel`, `advanceChannel`, `drawChannelSpark`):

- Each pushed SSE frame appends one immutable real sample `[t, tps]` to `ch.history` (decode and prefill independently).
- Between updates, `advanceChannel` only trims samples older than the two-minute window and updates smooth y-axis scaling; it never applies `exp(-(now - at) / tau)` decay to the leading edge and never appends synthetic `STEP` buckets.
- `drawChannelSpark` plots strictly `ch.history` with no fabricated `[now, ...]` tip, so the existing curve slides smoothly left at 60 fps without dipping toward zero or snapping back up when the next sample lands.
- When the scheduler pushes an explicit `0` sample (idle), that real sample is recorded; otherwise old samples simply scroll off the left edge of the two-minute window and animation stops once no nonzero samples remain in view.

Evidence: `cointos/dashboard.py`, `tests/cointos/test_dashboard_telemetry.py` (`test_sparse_samples_never_dip_chart_tip_toward_zero_between_updates`), `tests/cointos/test_dashboard_stream.py`.
