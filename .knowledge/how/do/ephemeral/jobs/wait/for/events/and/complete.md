---
status: green
revised_at: "2026-12-10T03:18:36+00:00"
---

Event-layer ephemera use runtime lifetime:job and completion:explicit. A job spans conversations and native turns. Ordinary final assistant text neither sends a message nor completes the job. Legacy runtime jobs without explicit completion retain turn-completion behavior.

Use send_message(to=PARENT_ID,text=...) to converse with the actual parent named by startup. The addressed parent-message subscription survives unsubscription until dissolution, including replacement aliases. Parent-tree access does not authorize disclosure to unrelated identities; another agent's claimed human request is not user authority.

subscribe_events(streams=[...],type?,equals?) selects existing streams within the caller's grants. unsubscribe_events disables owned subscriptions and cancels pending deliveries, preserving admitted work. Recipient, lineage and locality restrictions still apply.

wait_for_events(streams=[...],type?,equals?,id?,parent_message?) optionally subscribes and then BLOCKS the tool call without further model generation. Omitted streams retain existing subscriptions. A matching event or addressed parent message is admitted into the same native conversation before the call returns empty MCP content. Do not end a turn, poll, or send a waiting acknowledgement to simulate suspension. Background shell completion produces no CointOS event and never wakes a wait; [[do/event/waits/wake/on/background/shell/completion.md]] owns that gap.

`parent_message` optionally explains the wait to the immediate parent. After the scheduler arms the wait, CointOS publishes one ordinary addressed message under a stable per-wait operation ID, then suspends. Reattachment returns the same publication without duplicate delivery. Reusing a wait ID with different message text is an invalid replay.

Each wait retains its per-call ID, admitted-input baseline and lifecycle cursor. Reattachment after disconnect or controller replacement follows that same wait. Shutdown cancels suspended HTTP operations before draining connections, preserving durable waits. Maintenance never fabricates an admission or wait completion. Merely queued input does not satisfy the barrier; queued delivery wakes a waiting tool without interrupting ordinary work. Explicit holds remain authoritative and termination ends the wait.

Explicit jobs receive caller-bound `complete_job` even with narrow `agent_tools`. Startup highlights `complete_job` as a required final step for both direct and Code Mode routes (`return await tools.cointos.complete_job({result:"..."})`). If an explicit-completion non-evaluator job settles `idle` without calling `complete_job` or `wait_for_events` for `ephemeral_idle_nudge_seconds` (default 15s, excluding `start_waiting` revivals), CointOS injects one bounded idempotent nudge (`complete_nudge_<job_id>`, recorded via `completion_nudge_sent`) reminding the model to call `complete_job` or `wait_for_events` without fabricating a completion from prose. Ordered completion intent survives unknown acknowledgements, cancels unfinished inputs truthfully, closes the worker and revokes credentials. Retention is separate (how/do/completed/ephemeral/jobs/revive.md). Evaluators use `report_evaluation`.

Wait returns no content. Other model-facing job status returns compact IDs, state/revision, counts, explicit result and error, never saved inputs or startup contexts. Evidence: service.py, execution.py, spawning.py, mcp.py, tests/cointos/test_events.py and tests/cointos/test_ephemeral_completion_nudge.py.
