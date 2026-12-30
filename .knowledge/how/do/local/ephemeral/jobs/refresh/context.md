---
status: green
revised_at: "2026-12-30T23:41:54+00:00"
---

Non-compacting local jobs follow the Coin pressure and handoff policy. Ordinary and scheduled jobs get `context_reset_threshold` from `context_guard_threshold` (default 0.80) and a rotating `event_history` window (`max_events: 50`, `trim_events: 20`). Their original assignment stays alongside the selected window. Only accepted model-facing events for this job lineage enter by default. `include_event_history` delegates parent scope explicitly. Compacting jobs retain native history.

Delivery, periodic pressure checks and turn completion share the same `context_controls` record keyed by job origin. The notice asks the job to save knowledge and call `refresh_context` with its handoff. The job ends that turn without calling `complete_job`. Local standalone schedules therefore use explicit completion too. The refresh reuses the job tree, station grants, parent and origin while binding a fresh execution and redirecting subscriptions. Acknowledgement loss replays the frozen continuation. External interactive clients manage their own contexts.

See [[how/does/proactive/context/rollover/work.md]] for phase transitions. Generated fixtures in `tests/cointos/test_spawn_contract.py` exercise automatic pressure without a delivery, recipient isolation, pause, handoff, lost admission acknowledgements and scheduled completion.
