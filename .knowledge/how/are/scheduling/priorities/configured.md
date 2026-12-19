---
status: green
revised_at: "2026-12-19T13:51:34+00:00"
---

The CointOS Scheduler runs a single-pool priority lottery over eligible admitted contenders using one positive finite `priority` value (the old separate `weight` / integer-tier split is removed with no compatibility alias). Without the initial-prefill group adjustment, each slice gives contender n probability p(n)/Σp. Positive priorities give a nonzero chance, not a bounded maximum wait. Native calls are nonpreemptible, so safe scheduling opportunities can also be far apart. While both groups exist, initial-prefill priorities are scaled to the configured maximum-prefill share (default 75%). Local admission orders the wait queue by descending `priority` (FIFO tie-break) and may preempt strictly lower-`priority` active slots.

David's required ordering is ephemera < user-driven interactive work << coins. Strict selection priority levels are a regression: scheduler rewrite `d671f05` replaced the lottery with levels and removed the intended relative shares.

CointOS config `priorities` and `cointos/priorities.py` defaults are:

```json
"priorities": {"identities": 1000, "interactive": 100, "ephemera": 2}
```

- `identities` applies to persistent coins unless an identity definition overrides `priority`. At startup CointOS pushes resolved priorities through scheduler `POST /instances/ID/configuration` with `{"priority": P}`.
- `interactive` applies to jobs spawned directly by an interactive session (`__interactive__`).
- `ephemera` supplies the fallback for direct identity children and standalone scheduled jobs. Optional `children_by_identity` maps exact persistent identity IDs to priorities for their direct children. Optional `scheduled` applies to standalone scheduled jobs regardless of notification recipient. Both take positive finite numbers and resolve at launch. For example, `"priorities": {"ephemera": 3, "children_by_identity": {"alice": 7}, "scheduled": 1}` gives Alice’s direct children 7, other identities’ direct children 3 and standalone scheduled jobs 1. Changing these defaults leaves accepted jobs unchanged.
- Deeper descendants inherit their parent `priority`; explicit spawn `configuration.priority` wins.

External OpenCode/private bindings use scheduler `driver:external`. Scheduler `external_client_priority` overrides their own priority at request time; keep it consistent with CointOS `priorities.interactive`. The configs are separate. `dispatch_pool` refreshes priorities from instance state on each loop and updates admission tiers, so configuration changes affect live queued/native jobs without replacing the request or worker.

A temporary scoped priority increase can establish that a stalled owner is still executing. Restore the original value and verify resumed decode/output; temporary recovery is not a permanent liveness guarantee. Do not silently replace the lottery with strict levels or cumulative debt.

Evidence: `cointos_scheduler/scheduler.py:pick`, `admission.py`, `service.py:dispatch_pool`, `scheduling_tier`, `configure`; `cointos/priorities.py`, `scheduled_ephemera.py`, `tests/cointos/test_scheduled_ephemera_and_sources.py`, `parentage.py:spawn_class`, `spawning.py`; `tests/cointos/test_priorities.py`, `tests/scheduler/test_priority_configuration.py`, `test_local_admission_cap.py`, and `test_runtime.py:Lottery`.
