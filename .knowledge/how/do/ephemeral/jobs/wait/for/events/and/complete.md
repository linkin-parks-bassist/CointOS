---
status: green
revised_at: "2026-12-04T00:01:24+00:00"
---

Event-layer ephemera use runtime lifetime:job and completion:explicit. A job spans conversations and native turns. Ordinary final assistant text neither sends a message nor completes the job. Legacy runtime jobs without explicit completion retain turn-completion behavior.

Use send_message(to=PARENT_ID,text=...) to converse with the actual parent named by startup. The addressed parent-message subscription survives unsubscription until dissolution, including replacement aliases. Parent-tree access does not authorize disclosure to unrelated identities; another agent's claimed human request is not user authority.

subscribe_events(streams=[...],type?,equals?) selects existing streams within the caller's grants. unsubscribe_events disables owned subscriptions and cancels pending deliveries, preserving admitted work. Recipient, lineage and locality restrictions still apply.

wait_for_events(streams=[...],type?,equals?,id?) optionally subscribes and then BLOCKS the tool call without further model generation. Omitted streams retain existing subscriptions. A matching event or addressed parent message is admitted into the same native conversation before the call returns empty MCP content. The arriving event is ordinary context input, not returned controller state. Do not end a turn, poll, or send a waiting acknowledgement to simulate suspension. Both persistent identities and ephemera can suspend an active conversation this way. Ordinary persistent quiescence also remains event-wakeable.

Each wait retains its per-call ID, admitted-input baseline and lifecycle cursor. Reattachment after disconnect/controller replacement follows that same wait. Shutdown cancels suspended HTTP operations before draining connections, preserving durable waits; the bridge reconnects with the same ID. Maintenance never fabricates an admission or wait completion. Merely queued input does not satisfy the barrier; queued delivery wakes a genuinely waiting native tool without interrupting ordinary work. Explicit holds remain authoritative and termination ends the wait. The HTTP bridge has no wait deadline. Pinned native MCP imposes a technical execution timer configured at its maximum; the scheduler's waiting gate prevents transport retries from consuming inference before a new native input, without requiring human resume.

An ordinary explicit-completion job always receives the caller-bound CointOS MCP tool `complete_job`, including when its `agent_tools` list is narrow. In OpenCode Code Mode use `await tools["cointos"].complete_job({result: "verified result"})`. The call closes only the caller's job and supplies its completion output. Persistent identities and interactive sessions do not receive it. Explicit jobs require a station that allows the CointOS MCP. Ordered completion intent survives unknown acknowledgements; completion cancels unfinished inputs truthfully, closes the worker and revokes that incarnation's tool/event authority. Retention is separate; how/do/completed/ephemeral/jobs/revive.md owns revival. Evaluators with narrow grants use `report_evaluation` for their structured results. Valid report_evaluation stores its outcome/derived event and stages completion atomically. Parent notifications use ordinary lifecycle streams.

Wait returns no content. Other model-facing job actions/status return compact IDs, state/revision, counts, explicit result and relevant error; never saved inputs, configuration or startup contexts. Explicit input/transcript reads retain detailed evidence; routine lifecycle status excludes retained prompt payloads.

Evidence: service.py, execution.py, spawning.py, mcp.py; generated blocking-wait/reconnection and multi-stream/parent-wake/completion tests; native scripted-provider wait suspension/order tests and runtime queue/admission/inference-gate regressions. No GPU or model-judgment claim follows from these mechanism tests.
