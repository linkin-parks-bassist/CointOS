---
status: green
revised_at: "2026-12-30T23:42:07+00:00"
---

`cointos/context_control.py` is the sole authority for context pressure, delivery holds, save notices, refresh and continuation. Its durable `context_controls` record owns the phase: `open`, `draining`, `requested`, `creating`, `bound`, `complete`. Delivery, completion push and maintenance submit observations under the same target lock and keep no separate warning or rollover state. Existing `context_resets` records are imported once and removed; an already-admitted notice is not reissued.

For non-compacting identities, `context_reset_threshold` is a finite number strictly between zero and one. Pressure uses owner-scoped telemetry with receipt fallback, the backend context denominator, and an output reservation plus a 4096-token margin. Usage cannot decrease within the execution's record because an auxiliary request is shorter. A committed hold keeps observing: `assess()` refreshes `used`, `limit`, `ratio` and `near_ceiling` and records its last measured token growth (`observed`). Draining holds ordinary deliveries through successor admission despite cached low usage. A bound Telegram message starting with `!i` bypasses only context pressure. `context.py` strips the prefix and following whitespace from projected text or captions while preserving the stored event.

Delivery and pressure checks share one frozen notice and receipt per execution. Retries and restarts reuse its ID and body. The notice requests saving durable knowledge and the remaining plan, calling `refresh_context` (Code Mode `tools.cointos.refresh_context`), then ending the turn.

Persistent agents and non-compacting local jobs can call `refresh_context(id, handoff)` independently of the threshold; the handoff names the next step and tree addresses. CointOS waits while the execution is measurably working: a live engine job, another outstanding request, or token growth keeps the hold. The notice itself does not count as other work. After that turn has failed twice with no growth for `ROLLOVER_STALL_SECONDS` (60 s), the execution cannot yield; the stored handoff, or the automatic continuation, binds without manual completion. Binding freezes a fresh packet, creates a deterministic successor, rebinds the identity, retires the predecessor and admits one continuation input. A completed save/yield notice uses a continuation instruction to consult the saved plan; idle pressure at the safety ceiling skips an impossible save turn.

Create and input acknowledgements replay across controller replacement. Identity and execution holds block rollover. `cointos-service pause ID --hereditary` holds Coin and active descendants independently of model delivery. `cointos-service resume ID` preserves separate child holds. See `cointos/cli.py`. Previous transcripts remain available through selected-turn reads. Backend, station, knowledge ownership, privacy and compaction settings carry forward. Incoming events target the successor.

`context_reset_threshold` does not govern native compaction or terminal exhaustion; those retain the scheduler's contract. A native refusal reported as `native batch tokens or context` is a context-length error in `cointos_scheduler/model.py`, so the turn exhausts instead of replaying an impossible prompt.

Maintain state and knowledge continuously. Refresh checks handoff text only. Recover omissions from prior turns, especially after automatic continuation.

Scheduler `ctxrefresh_*` requests measure admission delay (`admitted_at − created_at`) and subsequent waiting and processing (`completed_at − admitted_at`). Neither isolates tree work or measures successor startup.

![[how/do/local/ephemeral/jobs/refresh/context.md]]

Evidence: `context_control.py`, `service.py`, `mcp.py`, `cointos_scheduler/model.py`; generated tests in `test_context_control.py`, `test_context_rollover.py`, `test_flood_and_context_guard.py`, `test_inference_hardening.py` and the completion-push test in `test_push_pipeline.py`.
