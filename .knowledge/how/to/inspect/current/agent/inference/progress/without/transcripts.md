---
status: green
revised_at: "2026-12-11T03:55:10+00:00"
---

Read the authenticated scheduler `GET /telemetry` endpoint for content-free inference counters and `GET /instances/ID/status` for execution phase, request admission states and activity. Compare generated or prefill counters across samples; a running request or live process alone does not establish inference progress. A paused step job can retain its prompt, report `running=1` and `reading=true`, and show its last prefill count for the duration of the hold. Resolve the identity’s current instance, check its durable pause/resume events, and compare the live request with GPU admission and successive counters. An empty admission pool and unchanged counters on a paused job distinguish a held turn from continuous prefill. `queued_at` is the age of the request.

`cointos_scheduler/inference_control.py:snapshot` builds telemetry from pooled and request-mode observations. `cointos_scheduler/service.py` attaches the activity tracker's snapshot to instance status. When reporting progress for a protected identity, select only counters, phases and request-state metadata; do not export prompt text, native transcript content or whole station configuration, which can include actor credentials.

[[how/does/scheduler/telemetry/preserve/queue/age/without/inventing/token/progress.md]] owns observation limits and queue-age semantics.
