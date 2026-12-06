---
status: green
revised_at: "2026-12-06T06:52:56+00:00"
---

The scheduler records a fixed wall-clock `queued_at` for each live inference request. `metrics.new()` creates it for request-mode forwarding; pooled step jobs record it when enqueued in `service.py`. `inference_control.snapshot()` projects each request's timestamp and the oldest valid timestamp among an instance's live requests. A telemetry poll or newer request cannot reset an older wait. Missing legacy timestamps and invalid values remain null.

`updated_at` remains evidence of actual native-step or streamed progress. Enqueueing and sampling do not generate tokens or advance that clock. The enqueue timestamp remains available during execution to bound first-progress waits, and observations disappear when their live requests are removed. The sidecar already uses `max(updated_at, queued_at)` to detect genuine queue stalls without counting preceding idle time, including queues with no first token and null `updated_at`.

`queued:1, running:0` means pre-dispatch waiting, not necessarily admission waiting. Match inference IDs against `admission.pools.*.active_ids` and `queued_ids`. An admitted request can still await the weighted lottery. Request-mode `dispatch_pool()` awaits an entire upstream HTTP turn before selecting again; safe preemption requires a step backend. This correction changes neither priorities nor lottery, admission limits, alerts or thresholds. It requires a safely timed scheduler replacement to affect a retained controller; do not restart inhabited services merely to qualify telemetry.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest tests/scheduler/test_request_telemetry.py tests/cointos/test_health_sidecar.py -q
```
