---
status: green
revised_at: "2026-12-14T07:49:55+00:00"
---

**Standing rule: no inferred-zero values while a phase is running.** The scheduler pushes explicit `decoding` and `prefilling` phase flags on `/telemetry/stream` (relayed on `/dashboard/stream`) whenever execution starts, switches between prefill and decode, or finishes (`cointos_scheduler/throughput.py:Meter.set_phase`, wired from `control_socket.py` and `service.py`).

A flat rate can be the last observed sample. The request count uses a different signal. Inference control infers execution from a returned step's prompt length, while control_socket announces prefill before the native call returns. The first step can therefore appear as waiting with a positive prefill rate. See [[how/to/measure/local/ephemeral/inference/overhead.md]].

In the browser (`cointos/dashboard.py`: `ingestChannel`, `advanceChannel`, `drawChannelSpark`):

- **While running (`decoding: true` / `prefilling: true`)**: the channel's 1-pole EMA tracks only real observed rate samples from pushed frames and **never** decays toward zero between updates — eliminating tip jiggle and Bart Simpson humps even across multi-second chunks.
- **Once not running (`decoding: false` / `prefilling: false`)**: the channel's target drops to `0` and smoothly EMAs down to `0.0`, so prefill glides down cleanly when decode starts and both channels return to `0.0` when idle.
- Plotted history is immutable at `0.25 s` cadence and slides smoothly left at 60 fps.

Evidence: `cointos_scheduler/throughput.py`, `cointos_scheduler/control_socket.py`, `cointos_scheduler/service.py`, `cointos/dashboard.py`, `tests/scheduler/test_throughput.py`, `tests/cointos/test_dashboard_telemetry.py::test_sparse_samples_never_dip_chart_tip_toward_zero_between_updates`.
