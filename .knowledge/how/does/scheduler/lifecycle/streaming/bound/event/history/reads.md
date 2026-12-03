---
status: green
revised_at: "2026-12-03T03:31:03+00:00"
---

`cointos_scheduler.lifecycle_push` filters lifecycle event kinds and `seq > after` in SQLite, optionally by owner, before decoding bodies. Output/token/chunk events are excluded. The SSE loop advances its durable cursor after each write, then queries again; it subscribes before reading so racing commits are not lost, and uses heartbeat wakeups when idle.

There is no fixed row/byte batch limit in `lifecycle_events` or `read_lifecycle_events`: an initial or lagging cursor materializes every matching lifecycle event. The ordinary `/events` polling API separately exposes full event bodies. Neither interface should be described as a hard memory cap. Current RSS diagnosis found roughly 2.4 MB of non-output/chunk event bodies, much smaller than the retained request ledger; this does not prove event allocations can never matter.

Generated `tests/scheduler/test_lifecycle_push.py` covers filtering, cursors, reconnect/replay, burst delivery and commit wakeups. Adding a batch limit would require preserving the SSE loop's continue-until-drained cursor semantics.
