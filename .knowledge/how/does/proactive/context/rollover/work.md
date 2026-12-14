---
status: green
revised_at: "2026-12-14T04:48:48+00:00"
---

`cointos/context_control.py` is the sole authority for persistent context pressure, delivery holds, save notices, refresh and continuation. Its durable `context_controls` record owns the phase: `open`, `draining`, `requested`, `creating`, `bound`, `complete`. Delivery, completion push and maintenance submit observations under the same identity lock and keep no separate warning or rollover state. Existing `context_resets` records are imported once and removed; an already-admitted notice is not reissued.

For non-compacting identities, `context_reset_threshold` is a finite number strictly between zero and one. Pressure uses owner-scoped telemetry with receipt fallback, the backend context denominator, and an output reservation plus a 4096-token margin. Usage cannot decrease within the execution's record because an auxiliary request is shorter. A committed hold keeps observing: `assess()` refreshes `used`, `limit`, `ratio` and `near_ceiling` and records its last measured token growth (`observed`). Once draining, event delivery stays held until replacement and continuation admission; a cached low-usage classification cannot reopen it.

Exactly one frozen save/refresh notice is admitted per execution; the delivery guard and pressure sweep share that notice and receipt. Lost acknowledgements retry its stable ID and body, and controller replacement does not manufacture another warning. The notice asks the agent to save durable facts and the remaining plan, call `refresh_context`, then end the turn; when that tool is not direct it names the Code Mode path (`tools.cointos.refresh_context`). No recurring injection interrupts the save attempt.

Persistent agents can call `refresh_context(id, handoff)` independently of the threshold; the handoff names the next step and tree addresses. Acceptance durably holds new event admission. CointOS waits while the execution is measurably working: a live engine job, another outstanding request, or token growth keeps the hold. The notice's own queued or running request is not such work, because completing it is the transition. After that turn has failed twice with no growth for `ROLLOVER_STALL_SECONDS` (60 s), the execution cannot yield; the stored handoff, or the automatic continuation, binds without manual completion. Binding freezes a fresh packet, creates a deterministic successor, rebinds the identity, retires the predecessor and admits one continuation input. A completed save/yield notice uses a continuation instruction to consult the saved plan; idle pressure at the safety ceiling skips an impossible save turn.

Create and input acknowledgements replay across controller replacement. Identity and execution holds prevent progression; refresh does not resume them. Previous transcripts remain available through selected-turn reads. Backend, station, knowledge ownership, privacy and compaction settings carry forward. Incoming events target the successor.

`context_reset_threshold` does not govern native compaction or terminal exhaustion; those retain the scheduler's contract. A native refusal reported as `native batch tokens or context` is a context-length error in `cointos_scheduler/model.py`, so the turn exhausts instead of replaying an impossible prompt.

Maintain state and knowledge continuously. Refresh checks handoff text only. Recover omissions from prior turns, especially after automatic continuation.

Scheduler `ctxrefresh_*` requests measure admission delay (`admitted_at − created_at`) and subsequent waiting and processing (`completed_at − admitted_at`). Neither isolates tree work or measures successor startup.

Evidence: `context_control.py`, `service.py`, `mcp.py`, `cointos_scheduler/model.py`; generated tests in `test_context_control.py`, `test_context_rollover.py`, `test_flood_and_context_guard.py`, `test_inference_hardening.py` and the completion-push test in `test_push_pipeline.py`.
