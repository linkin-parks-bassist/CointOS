---
status: green
revised_at: "2027-01-02T10:43:50+00:00"
---

Local agent admission applies `max_wait_seconds` (default 60 s, positive finite service config) to benched seats as well as request slots. A waiting agent that reaches the bound is overdue and promoted ahead of event tier and priority, oldest first. If every seat is full, `reconcile_local_agents` preempts one unprotected active agent and records `local_admission_protected_until` (one wait window) so a higher tier or priority cannot immediately bench it again. The protection clears when `dispatch_pool` reports a completed local step for that owner in `local_agent_served` or when the bound expires. `dispatch_pool` keeps `wait_since` for benched and admission-queued local jobs so repeated benching windows cannot reset the dispatch overdue bound; selection resets it, while paused and retry-delayed jobs do not accrue wait. Under the bound, local admission still orders its wait queue by descending priority (FIFO tie-break) and may preempt strictly lower-priority active slots. The admission request pool uses the same bound: an overdue queued request is promoted oldest-first ahead of priority, `rebalance` rotates out one unprotected active request and spills its snapshot when enabled without raising the concurrency cap, overdue promotions stay protected until `mark_served`, and queued wait survives `suspend` across benched windows.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest -q tests/scheduler/test_admission_wait_fairness.py tests/scheduler/test_local_agent_admission.py tests/scheduler/test_local_admission_cap.py tests/scheduler/test_scheduler_fairness.py
```
