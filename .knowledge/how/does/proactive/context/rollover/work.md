---
status: green
revised_at: "2026-12-05T12:41:44+00:00"
---

`cointos/context_control.py` is the sole authority for persistent context pressure, delivery holds, save notices, refresh and continuation. Its durable `context_controls` record owns the phase: `open`, `draining`, `requested`, `creating`, `bound`, `complete`. Delivery, completion push and maintenance submit observations to this controller under the same identity lock. They do not keep separate warning or rollover state. Existing `context_resets` records are imported once and removed; an already-admitted notice is not reissued.

For non-compacting identities, `context_reset_threshold` is a finite number strictly between zero and one. Pressure uses owner-scoped telemetry with receipt fallback, the backend context denominator, and an output reservation plus 4096-token safety margin. Token usage cannot decrease within the execution's control record because an auxiliary request is shorter. Once draining, full event delivery stays held until replacement and continuation admission. Cached low-usage classifications cannot reopen it.

Exactly one frozen save/refresh notice is admitted per execution. The delivery guard and periodic pressure sweep use that same notice and receipt. Lost acknowledgements retry its stable ID and body; controller replacement does not manufacture another warning. The notice asks the agent to save durable facts and its remaining plan, call `refresh_context`, then end the current turn. No recurring pressure-warning injection interrupts the save attempt.

Persistent agents can call `refresh_context(id, handoff)` themselves, independently of the threshold or automatic guard setting. The handoff describes the next step and relevant tree addresses. Acceptance durably holds new event admission. CointOS waits for scheduler inputs and native generation to settle, freezes a fresh startup/history packet, creates a deterministic successor, binds the same identity, retires the predecessor and admits one deterministic continuation input containing the handoff. The fresh execution starts without an unrelated external event. A completed automatic save/yield notice follows this same path using a continuation instruction to consult the saved plan; idle pressure at the safety ceiling skips an impossible save turn.

Create and input acknowledgements are replayable across controller replacement. Identity and execution holds prevent progression; refresh does not resume them. Previous transcripts remain available through explicit selected-turn reads. Backend, station, knowledge ownership, privacy and compaction settings carry forward. Old admitted inputs are not blindly replayed as new instructions. Incoming events stay in the normal durable outbox and target the successor after refresh.

`context_reset_threshold` does not govern native compaction or terminal exhaustion. Those retain the scheduler's separate execution contract; context refresh never changes scheduler execution state directly.

Evidence: `context_control.py`, `service.py`, `mcp.py`; generated tests in `test_context_control.py`, `test_context_rollover.py`, `test_flood_and_context_guard.py` and the actual HTTP/SSE completion-push test in `test_push_pipeline.py`. They cover shared warning ownership, lower observations, lost acknowledgements, holds, predecessor retirement and one continuation without an external wake.
