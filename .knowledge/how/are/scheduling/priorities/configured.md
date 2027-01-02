---
status: green
revised_at: "2027-01-02T10:43:57+00:00"
---

The CointOS Scheduler runs a single-pool priority lottery over eligible admitted contenders using one positive finite `priority` value (the old separate `weight` / integer-tier split is removed with no compatibility alias). Without the initial-prefill group adjustment, each slice gives contender n probability p(n)/Σp. `dispatch_pool` records each continuously eligible contender's wait since last selection; at `max_wait_seconds` (default 60 s, positive finite config override) it is overdue and wins ahead of the lottery, oldest first, one slice each when simultaneous. Paused/retry-delayed contenders do not accrue wait; benched and admission-queued local waiters preserve wait across suspension; selection resets it. Weights still govern every non-overdue draw; this is a bounded-wait reservation, not strict levels or cumulative debt. Nonpreemptible native calls extend wall-clock wait by the current call and other overdue slices. While both groups exist, initial-prefill priorities are scaled to the configured maximum-prefill share (default 75%); an overdue decoder overrides that boost. Local admission ordering and preemption are unchanged; bounded wait:

![[how/are/local/agent/admission/waits/bounded.md]]

Scheduler background_priority orders foreign commands independently of inference selection; see [[how/to/run/background/gpu/commands/with/the/scheduler.md]].

Local agent seats are governed separately from request admission by two configurable pools, priority/age ordering and event priority tiers. [[how/are/local/agents/admitted/and/event/priorities/scheduled.md]] owns `max_local_agents`, `max_local_exempt_agents`, `local_agent_exempt`, `local_agent_preempt_ratio`, aging/dwell, overload auto-benching and critical event unbenching. `scheduling_tier` applies event-tier multipliers (normal 1, high 1000, critical 1,000,000) after the external-client override; `dispatch_pool` refreshes priorities each loop.

David's required standing ordering is ephemera < user-driven interactive work << coins. Strict selection priority levels are a regression: scheduler rewrite `d671f05` replaced the lottery with levels and removed the intended relative shares. Event priority levels are a separate scheduler-facing hint and do not change standing priorities or authority.

CointOS config `priorities` and `cointos/priorities.py` defaults are:

```json
"priorities": {"identities": 1000, "interactive": 100, "ephemera": 2}
```

- `identities` applies to persistent coins unless an identity definition overrides `priority`. At startup CointOS pushes resolved priorities through scheduler `POST /instances/ID/configuration` with `{"priority": P}`; it also pushes `local_agent_exempt`.
- `interactive` applies to jobs spawned directly by an interactive session (`__interactive__`).
- `ephemera` supplies the fallback for direct identity children and standalone scheduled jobs. Optional `children_by_identity` maps exact persistent identity IDs to priorities for their direct children. Optional `scheduled` applies to standalone scheduled jobs regardless of recipient. Both take positive finite numbers and resolve at launch; changing defaults leaves accepted jobs unchanged.
- Deeper descendants inherit their parent `priority`; explicit spawn `configuration.priority` wins.

External OpenCode/private bindings use scheduler `driver:external`. Scheduler `external_client_priority` overrides their own priority at request time; keep it consistent with CointOS `priorities.interactive`. `dispatch_pool` refreshes priorities from instance state each loop and updates admission tiers, so configuration changes affect live queued/native jobs without replacing the request or worker.

A temporary scoped priority increase can establish that a stalled owner is still executing. Restore the original value and verify resumed decode/output; temporary recovery is not a permanent liveness guarantee. Do not silently replace the lottery with strict levels or cumulative debt.

Evidence: `cointos_scheduler/scheduler.py:pick`, `admission.py`, `local_agents.py`, `service.py:dispatch_pool`, `scheduling_tier`, `configure`, `reconcile_local_agents`; `cointos/priorities.py`, `event_priority.py`, `scheduled_ephemera.py`, `tests/cointos/test_scheduled_ephemera_and_sources.py`, `parentage.py:spawn_class`, `spawning.py`; `tests/cointos/test_priorities.py`, `test_event_priority.py`, `tests/scheduler/test_priority_configuration.py`, `test_local_admission_cap.py`, `test_local_agent_admission.py`, `test_scheduler_fairness.py`, `test_runtime.py:Lottery`.
