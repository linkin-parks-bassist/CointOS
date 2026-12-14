---
status: green
revised_at: "2026-12-14T22:39:32+00:00"
---

The independent health sidecar consumes every non-success scheduler/worker/transport error in `RUNTIME_ERROR_KINDS` (`native.error`, `inference.error`, `inference.failed`, `inference.stalled`, `inference.stall_abort`, `request.failed`, `request.interrupted`, `daemon.failed`, `daemon.crash_loop`, `daemon.died`, `instance.configuration_error`, `credential.renewal_needed`, `credential.retry`, `context.exhausted`) via `LIFECYCLE_KINDS`, which stays in exact parity with `cointos_scheduler.lifecycle_push.LIFECYCLE_KINDS`. Any novel provider reason string is preserved without an allowlist.

Non-retryable failures wake diagnostics immediately (`NON_RETRYABLE_ERROR_THRESHOLD = 1`). Retryable loops (`inference.error` with `transient != False`, `request.interrupted`, `daemon.failed`, `credential.retry`) wake at `RETRYABLE_LOOP_ALERT_THRESHOLD = 5`. The counter is per owner and kind, and it clears on `request.complete`, `daemon.ready`, or `instance.configuration_restored`. It also restarts whenever the worker reports an attempt or failure count of 1 or less: that is the worker opening a new retry sequence, so the earlier burst already recovered and must not be added to the next one (commit `c216e766`). A continuous loop still reaches the cap, and an event with no worker-reported counter keeps the defensive `max(previous + 1, reported)` tally. `request.interrupted` with reason `interrupted` is a deliberate cancellation, and reasons `worker-restart` and `backend-configuration` are recovery markers: the sidecar advances its cursor and logs them without counting, because one operator revert, worker start or backend refresh can interrupt every queued delivery at once. A real backend fault is reported separately as `instance.configuration_error` and still wakes immediately; other interruption reasons such as `worker-exit` keep the bounded loop threshold. Diagnostic wake and operator notification stay separate: no canned Telegram message is sent per failure, and diagnostic agents remain silent under `HEALTH_REPAIR_POLICY` when a condition is benign or resolved.

Runtime diagnostic facts coalesce by execution owner and bounded reason for 60 seconds. Earlier `native.error`, `inference.failed` and later terminal failures share diagnostic admission, and the durable scheduler SSE cursor prevents duplicate replay. Dry-run mode sends no Telegram message. Diagnostic execution, parent lifecycle delivery, and scheduler retry authority remain separate.

GitHub Copilot remains excluded outside the real `~/Work` subtree by router filtering and scheduler backend admission.

Evidence: `cointos_scheduler/lifecycle_push.py`, `cointos/health_sidecar.py:HealthSidecar.handle_runtime_event`, `HEALTH_REPAIR_POLICY`, `tests/scheduler/test_lifecycle_push.py`, and `tests/cointos/test_native_error_sidecar.py`.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest -q tests/cointos/test_native_error_sidecar.py tests/cointos/test_health_sidecar.py
```
