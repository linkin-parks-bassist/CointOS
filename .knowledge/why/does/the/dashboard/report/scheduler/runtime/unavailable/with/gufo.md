---
status: green
revised_at: "2026-12-05T11:24:40+00:00"
---

The dashboard's `Scheduler runtime unavailable` message conflates step-control availability with scheduler service health. In `cointos_scheduler/inference_control.py`, `settings()` sets `available` and `can_control` only when a local backend has `mode: step`. Request-mode local backends can execute while both flags are false. `snapshot()` likewise lists model weights only from step-mode local backends.

The Cointel Gufo configuration uses local request-mode backends. Its scheduler and CointOS services can therefore be active, `/v1/models` can advertise `Qwen3.8-Flash-Next-Gufo-Custom`, and GPU utilization can be high while the dashboard says unavailable and reports no resident model.

Live decode measurement also follows the native step path: `service.dispatch_pool()` binds the throughput accumulator around `model.step`, and `control_socket`/`native_http` observe token frames. Request mode uses `model.forward` without those observations, so its empty throughput accumulator produces 0.0 even during generation. The live stream connection indicator confirms delivery of that accumulator, not coverage of request-mode generation. Host GPU counters are sampled independently.

`dashboard.py` can infer Prefilling from a running instance without generated-token telemetry; this label does not establish Gufo's actual phase. Correcting the presentation requires distinguishing service health, step controls, and telemetry support, and adding a measured request-mode decode source before reporting a live rate.

Evidence: the implementations above and the Cointel dashboard/configuration, service-state and Gufo model-list probes checked on 5 December 2026. This diagnosis describes the current telemetry limitation; no runtime change is required to establish it.
