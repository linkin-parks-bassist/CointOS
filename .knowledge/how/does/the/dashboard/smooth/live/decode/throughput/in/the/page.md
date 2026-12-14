---
status: green
revised_at: "2026-12-14T08:14:23+00:00"
---

The local inference chart uses David's per-frame rule independently for decode and prefill. The scheduler pushes phase changes and measured rates over SSE. While a phase is active, x is its last measured rate. Otherwise x is zero, including on disconnect. Never insert zeros between measurements during active work or extend an active phase over a save, restore or scheduling wait.

For elapsed time dt in seconds, a = exp(-dt / 1.2) and v = a * previous_v + (1 - a) * x. The number and continuous trace show the same v. Integrate up to a transition before changing its input. Keep history at roughly 100 ms spacing and draw a single path through each series with shared tangents, including idle periods. David wants measurements at least five times per second during sustained activity. Frame rate alone cannot establish that.

See [[how/is/live/local/decode/throughput/measured.md]] for transport. Evidence in cointos/dashboard.py and tests/cointos/test_live_telemetry.py.
