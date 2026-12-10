---
status: green
revised_at: "2026-12-10T23:43:30+00:00"
---

No. A compatible backend model or URL edit stores the transient gate reason `backend configuration is being refreshed` in the instance's `configuration_error` field so `ensure_worker` admits no new inference, but the lifecycle fact it emits is `instance.configuration_refresh`, not `instance.configuration_error`. Only a real fault from `backend_error` (missing backend, station rejection, hosted backend without compaction) emits `instance.configuration_error`.

The stored field is an internal gate, not a claim of failure; `instance.configuration_restored` follows once the old runner is reaped and the signature updated. The health sidecar classifies `instance.configuration_error` as a high-severity runtime failure and ignores the refresh kind, so a planned edit no longer raises an `inference.failure` alert for every live instance.

Commit `adbe7503` made this split; the kind is registered in `cointos_scheduler.lifecycle_push.LIFECYCLE_KINDS` and the sidecar mirror. Regression: `tests/scheduler/test_backend_configuration.py::BackendConfiguration::test_changed_backend_is_a_refresh_not_a_configuration_fault`, which also asserts a removed backend still emits `instance.configuration_error`. A refresh that hangs still surfaces as `inference.stalled` from the worker watchdog.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest tests/scheduler/test_backend_configuration.py tests/scheduler/test_lifecycle_push.py -q
```
