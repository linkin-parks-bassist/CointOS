---
status: green
revised_at: "2026-12-11T22:35:32+00:00"
---

A live or waiting conversation continues by appending its next event while retaining assistant and tool work. Persistent identities use a recent working episode; `continuation_seconds` in `agent.json` defaults to 900 seconds. Zero requests a fresh selection between runs. Ephemera retain their whole job conversation across waits and revival.

At a cold episode start, select personal startup, the batch-rotating event window and the current event. The scheduler persists that request as the episode anchor. A subsequent persistent input admitted within the configured interval after the latest completed request reuses that anchor, frozen startup/history prefix and native trace. It does not re-import event-only history or resurrect native turns preceding the cold anchor.

`context_episodes` owns both the anchor and the active request whose admission selected it. Once selected, the episode stays fixed through that input's tool calls, recovery and controller replacement, even after the reuse interval expires. Existing projection receipts (`contexts.request` and `anchor_request`) recover this association for episodes created before the active-request field existed. Recency is reconsidered for the next input. Re-evaluating it mid-turn can select a missing recovery boundary and cause `invalid_request`; the admission binding prevents that switch.

The anchor and compaction association survive controller replacement. Existing instances bootstrap from their last projection receipt. Native compaction preserves working summaries. Persisted-offset fallbacks reconcile shifted or missing anchors; preserved ephemeral context handles a missing anchor before an offset exists. Cold selection still requires an exact unambiguous boundary.

Logical continuation and physical KV residency are distinct. Recent conversation state survives event delivery even when a cache probe is unavailable. Stable prefixes permit cache reuse when retained; a provider may prefill after eviction. Local native cache capture and exact-prefix restoration are owned by [[how/does/the/scheduler/restore/portable/inference/snapshots.md]]. Initial prompt checkouts can survive logical expiry and physical eviction without restoring expired conversation. Cache availability does not promise permanent per-identity RAM residency. Gateway identity uses credential owner, assistant lane and a hash of `body.user`; the scheduler defaults `user` to execution ID.

A cold wake after the idle interval selects a new startup/event window while retaining durable identity, personal tree, events and unfinished obligations. Startup, schema, event-window and compaction changes may change the prefix. Context selection deletes no transcript files. Tool declarations refresh mechanically; `system.tools` does not wake dormant agents by default.

Evidence: `cointos/context.py`, `service.py`, `tool_views.py`; `cointos_scheduler/context.py`, `service.py`; `tests/scheduler/test_context_continuation.py` covers mid-turn expiry, controller replacement, legacy receipt migration, fresh admission and private cleanup. Generated gateway tests in `tests/scheduler/test_context.py` cover retained tool traces and cold selection. These establish context mechanics, not physical KV residency or model judgment.
