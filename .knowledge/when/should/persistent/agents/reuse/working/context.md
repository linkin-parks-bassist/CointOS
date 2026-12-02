---
status: green
revised_at: "2026-12-02T13:53:35+00:00"
---

A live or waiting conversation continues by appending its next event; it does not become a new task or lose its assistant/tool work. Persistent identities use a recent working episode, with continuation_seconds in agent.json defaulting to900seconds. Zero requests a fresh selection between runs; active in-flight work retains its current episode regardless of age. Ephemera retain their whole job conversation across waits and revival.

At a cold episode start, select personal startup, the batch-rotating event window and the current event. The scheduler persists that request as the episode anchor. A subsequent persistent input within the configured interval after the latest completed request reuses the same anchor, startup/history prefix and native trace, appending the new event. It does not re-import an event-only history or resurrect native turns preceding the cold anchor. The anchor and compaction association survive controller replacement. Existing instances bootstrap from their last projection receipt. Native compaction preserves working summaries. Persisted-offset fallbacks reconcile shifted/missing anchors; preserved ephemeral context now also handles a missing anchor before any offset is available. The tested fix is deployed in the controller; a real affected job now projects with the explicit missing-anchor fallback and returns to running. The affected Qwen job subsequently generated a response and completed fresh shell/tool calls; job completion is separate.

Logical continuation and physical KV residency are distinct. The user's latest clarification requires recent conversation state to survive event delivery; an unavailable cache probe must not cause amnesia. Stable exact prefixes permit the existing CointOS/Halogen cache to continue when retained. A provider may prefill after eviction, and current APIs still do not prove per-identity RAM residency. Do not report a positive KV-cache hit merely from recency or an owner name. Gateway identity uses the credential owner, assistant lane and hash of body.user; the scheduler defaults user to the execution ID.

A cold wake after the idle interval uses a newly selected startup/event window; durable identity, personal tree, events and unfinished obligations remain. Changes to startup, schemas, batch windows or compaction may legitimately change a prefix. No transcript files are deleted by context selection.

Tool declarations refresh mechanically; system.tools does not wake dormant agents by default. Personal source/type guidance decides how events are handled. Compact job-tool receipts avoid echoing saved contexts into the model.

Evidence: cointos/context.py, service.py and tool_views.py; cointos_scheduler/context.py and service.py; generated/native scripted-provider continuation, cold-boundary, compaction and receipt-size tests. Native fixture evidence establishes projection and tool mechanics, not guaranteed physical cache residency or model judgment.
