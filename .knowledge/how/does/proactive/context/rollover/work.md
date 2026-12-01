---
status: green
revised_at: "2026-12-01T21:46:57+11:00"
---

**Proactive context rollover (`context_reset_threshold`, commit `b8a4396`):** Persistent identities may set `context_reset_threshold` in `agent.json` (a float strictly between 0 and 1, e.g. `0.75`, typically paired with `compaction: false`). On `request.complete` when no other requests are queued/running, `lifecycle.maybe_rollover_context()` checks latest token usage from runtime `/metrics` against the backend's full `context` window, the same denominator the OpenCode status bar uses; the backend `output` limit is deliberately not subtracted, so both displays report the same percentage. Once usage crosses the threshold, it queues a pre-reset flush turn so the identity can jot durable notes and open threads into its personal knowledge tree; when that flush turn completes, it retires the old instance and binds a fresh runtime instance with clean context and configured history.

The idle-only check is a deliberate design choice (David): rollover never interrupts a running turn, so usage at flush time can exceed the threshold after a long turn.

Evidence: `cointos/lifecycle.py`, `tests/cointos/test_context_rollover.py`.
