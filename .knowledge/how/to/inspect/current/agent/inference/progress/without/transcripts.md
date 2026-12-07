---
status: green
revised_at: "2026-12-07T00:30:36+00:00"
---

Read the authenticated scheduler `GET /telemetry` endpoint for content-free inference counters and `GET /instances/ID/status` for execution phase, request admission states and activity. Compare generated or prefill counters across samples; a running request or live process alone does not establish inference progress. Keep queued age separate from observed token progress.

`cointos_scheduler/inference_control.py:snapshot` builds telemetry from pooled and request-mode observations. `cointos_scheduler/service.py` attaches the activity tracker's snapshot to instance status. When reporting progress for a protected identity, select only counters, phases and request-state metadata; do not export prompt text, native transcript content or whole station configuration.

[[how/does/scheduler/telemetry/preserve/queue/age/without/inventing/token/progress.md]] owns observation limits and queue-age semantics.
