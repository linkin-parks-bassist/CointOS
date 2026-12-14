---
status: green
revised_at: "2026-12-14T08:20:22+00:00"
---

The local inference chart uses David's per-frame rule independently for decode and prefill. The scheduler pushes phase changes and measured rates over SSE. While a phase is active, x is its last measured rate. Otherwise x is zero, including on disconnect. Never insert zeros between measurements during active work or extend an active phase over a save, restore or scheduling wait.

For elapsed time dt in seconds, a = exp(-dt / 1.2) and v = a * previous_v + (1 - a) * x. The number and continuous trace show the same v. Append the timestamp and v once per visible animation frame using the browser's monotonic clock. Preserve every previous point until it scrolls off the left edge. Connect consecutive samples with straight segments, including the latest tip. Keep active vertical scaling. Never refit a previous segment or interpolate a temporary endpoint. Account for elapsed time on events when animation is suspended. David wants measurements at least five times per second during sustained activity. Frame rate alone cannot establish that.

See [[how/is/live/local/decode/throughput/measured.md]] for transport. Evidence in cointos/dashboard.py and tests/cointos/test_live_telemetry.py.
