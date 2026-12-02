---
status: green
revised_at: "2026-12-02T13:46:56+00:00"
---

The CointOS Scheduler runs a weighted lottery over eligible admitted contenders. Without the initial-prefill group adjustment, each slice gives contender n probability w(n)/Σw. Positive weights give a nonzero chance, not a bounded maximum wait. Native calls are nonpreemptible, so safe scheduling opportunities can also be far apart. While both groups exist, initial-prefill weights are scaled to the configured maximum-prefill share (default 75%). The lottery accepts `priority` for compatibility but does not use it for selection; the separate local admission layer uses priority/weight when allocating slots.

David's required ordering is ephemera < user-driven interactive work << coins, expressed as weights. Strict selection priority levels are a regression: scheduler rewrite `d671f05` replaced the weighted lottery with levels and removed the intended relative shares.

CointOS config `priorities` and `cointos/priorities.py` defaults are:

```json
"priorities": {"identities": 1000, "interactive": 100, "ephemera": 2}
```

- `identities` applies to persistent coins unless an identity definition overrides `weight`. At startup CointOS pushes resolved weights through scheduler `POST /instances/ID/configuration` with `{"weight": W}`.
- `interactive` applies to jobs spawned directly by an interactive session (`__interactive__`).
- `ephemera` applies to identity-spawned and scheduled jobs.
- Deeper descendants inherit their parent weight; explicit spawn `configuration.weight` wins.

External OpenCode/private bindings use scheduler `driver:external`. Scheduler `external_client_weight` overrides their own weight at request time; keep it consistent with CointOS `priorities.interactive`. The configs are separate. `dispatch_pool` refreshes weights from instance state on each loop and updates admission tiers, so configuration changes affect live queued/native jobs without replacing the request or worker. They are not frozen until completion.

A temporary scoped weight increase can establish that a stalled owner is still executing. Restore the original value and verify resumed decode/output; temporary recovery is not a permanent liveness guarantee. Do not silently replace weighted policy with strict levels or cumulative debt. More granular per-role policy remains undesigned.

Evidence: `cointos_scheduler/scheduler.py:pick`, `service.py:dispatch_pool`, `scheduling_tier`, `configure`; `cointos/priorities.py`, `parentage.py:spawn_class`, `spawning.py`; `tests/cointos/test_priorities.py`, `tests/scheduler/test_priority_configuration.py`, `test_local_admission_cap.py`, and `test_runtime.py:Lottery`.
