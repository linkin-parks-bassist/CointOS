---
status: green
revised_at: "2027-01-02T10:43:38+00:00"
---

Local agent admission has two configurable pools in `cointos_scheduler/local_agents.py` and `service.reconcile_local_agents` (settings through `/scheduler`, persisted like other scheduler tuning):

- General pool: `max_local_agents` (default 4). Exempt pool: `max_local_exempt_agents` (default 3). An instance opts into the exempt pool with `local_agent_exempt: true` (identity definition, spawn `configuration`, or `POST /identities/<id>/local-agent`; pushed by CointOS identity scheduling). Persistent coins do not hold seats while idle; they count when they have pending input requests or a turn in flight.
- An engaged local instance has pending input requests (queued/running/interrupted/failed), a fresh uncompleted job, `active_request`, or a live local inference pool job. Its seat spans the turn and consecutive tool/inference calls. Benched agents have `local_admission: benched` in the durable instance record; workers only begin a queued turn when `local_admission: active`, and `ensure_worker` does not start a benched execution.

Ordering and preemption use event tier (critical > high > normal) and standing priority/age. Queued agents are chosen by tier, aged priority (`local_agent_aging_seconds`, default 300; multiplicative wait credit), then oldest wait. Preemption at the admission boundary requires a higher event tier, or same-tier (not critical) base priority at least `local_agent_preempt_ratio` (default 2) times the victim after `local_agent_min_active_seconds` (default 5). Critical never preempts critical; if all active agents are critical, the newcomer waits by priority and age. `max_concurrent_local` (default 4) remains the inference-request admission cap and grows by the number of active exempt agents, so exempt work does not consume general slots.

Benching suspends an active inference request through `LocalAdmissionPool.suspend` without promoting another or spilling snapshots: the paused native state stays warm in RAM and Halogen prompt-cache mode 2 avoids SSD snapshot writes (`HALOGEN_CACHE_DIR` disk mode is not enabled).

![[how/are/local/agent/admission/waits/bounded.md]]

Events have levels normal/high/critical in `cointos/event_priority.py`. Explicit `priority` on publish is stored in event_labels; otherwise `event_priorities` config classifies streams/types/publishers, with bound Telegram messages, dashboard messages and dashboard chat defaulting to critical (`user`). Delivery passes `event_priority` to the scheduler input; the scheduler stores the normalized level and derives the instance's `local_event_priority` from its pending inputs. Numeric scheduling uses multipliers 1000/1e6 in `scheduling_tier`; a critical request is unbenched or given a dominant lottery share while lower-weight contenders still receive overdue slices after `max_wait_seconds`. When all active contenders are critical, priority+age decides.

`local_agents_loop` clears and waits on `local_agents_wake` + WAL inotify (`timeout=None` when idle; timed deadlines only when benched/overloaded), querying via `instances_local_admission` and `requests_admission_status` batched pending-only lookups and skipping no-op write transactions.

Overload detection records step samples (prefill vs generated tokens) in `dispatch_pool`. Repeated prefill (`local_agent_overload_window_seconds` default 45, `local_agent_overload_prefill_ratio` default 0.6, at least 2 s/2 events) or memory headroom below `local_agent_min_headroom_bytes` (default 1 GiB) triggers overload for `local_agent_overload_hold_seconds` (default 15). Overload caps the general pool at `local_agent_overload_cap` (default 1) plus engaged general critical agents, whose unbenchable seats would otherwise consume the tightened cap and starve all non-critical work. Telemetry exposes `admission.local_agents` counts, IDs, caps, overload state and request numbers.

Proof:

```bash
cd /home/david/Projects/CointOS && .venv/bin/python -m pytest -q tests/scheduler/test_local_agent_admission.py tests/scheduler/test_local_admission_cap.py tests/scheduler/test_scheduler_fairness.py tests/scheduler/test_admission_wait_fairness.py tests/cointos/test_event_priority.py tests/cointos/test_local_agent_property.py
```
