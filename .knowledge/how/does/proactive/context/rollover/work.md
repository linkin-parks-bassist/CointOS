---
status: green
revised_at: "2026-12-01T18:19:16+11:00"
---

**Proactive context rollover (`context_reset_threshold`, commit `2b3b4c9`):** Persistent identities may set `context_reset_threshold` in `agent.json` (a float strictly between 0 and 1, e.g. `0.75`, typically paired with `compaction: false`). On `request.complete` when no other requests are queued/running, `lifecycle.maybe_rollover_context()` checks latest token usage from runtime `/metrics` against the input budget: backend `context` minus backend `output` when that reserve is set (131072 − 32768 = 98304 for a 128k backend). The threshold is a fraction of that budget, not of the window the OpenCode status bar reports, so the flush notice states usage against both. Once usage crosses the threshold, it queues a pre-reset flush turn so the identity can jot durable notes and open threads into its personal knowledge tree; when that flush turn completes, it retires the old instance and binds a fresh runtime instance with clean context and configured history.

Known limitation: the check runs only when the identity is idle, so one long tool-heavy turn can pass the threshold unnoticed and reach the flush above 100% of the budget (observed: 65% threshold, flush at 101%). Checking after each completed request inside a turn is the open fix.

Evidence: `cointos/lifecycle.py`, `tests/cointos/test_context_rollover.py`.
