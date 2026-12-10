---
status: green
revised_at: "2026-12-10T18:10:11+00:00"
---

No. `cointos_scheduler.service._prepare_backend_refresh` skips instances whose `state` is `stopped`, `deleted`, `exhausted` or `complete`, or that carry `exhausted`, through `is_terminal_metadata()`. Backend validation, signature comparison, credential reconciliation and the runner reap run only for an instance that is active or resumable; `resume` and the maintain loop reconcile it again once it is active. Before commit `6c2c0b68` only `deleted` was skipped, so a controller startup or maintain pass could emit `instance.configuration_error` for a stopped ephemeral job whose hosted backend had since been removed from the configuration. The health sidecar classifies `instance.configuration_error` as a high-severity runtime failure, so that stale record raised an `inference.failure` alert for work that was already terminal and not running.

A dormant instance retains any `configuration_error` already stored; it is not cleared until a later successful reconciliation. Do not treat a removed backend on a stopped instance as evidence that inference or the scheduler is unhealthy.

Regression: `tests/scheduler/test_backend_configuration.py::BackendConfiguration::test_terminal_instance_does_not_raise_configuration_alert`.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest tests/scheduler/test_backend_configuration.py -q
```
