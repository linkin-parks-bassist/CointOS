---
status: green
revised_at: "2026-12-10T20:07:30+00:00"
---

Managed OpenCode live-event handling defaults to inject into the retained session; queue is an explicit alternative. Resolution order is subscription delivery_mode, agent.json stream_event_delivery[stream], stream delivery_mode, agent event_delivery, then inject. Messages use this same event pipeline and generic runtime inputs endpoint.

![[how/are/event/deliveries/paced/fairly/across/agents.md]]

External Codex sessions use strict active-turn steering without a conversation-queue fallback; [[how/does/codex/event/steering/work.md]] owns that transport.

Local streaming inference yields during reasoning or ordinary output when a newly admitted input is observed. Partial assistant content is retained and event text is inserted without an extra task-switch directive. Tool-call fragments and their output protocol are protected. Native steer supplies safe admission; runtime stream yielding adds the immediate local interruption. Hosted requests wait for the provider response boundary. Compaction generation is atomic. Generated native tests establish local text/reasoning interruption before natural completion, partial-trace retention, protected tool fragments and hosted boundary behavior; dedicated GPU latency/performance remains unqualified.

New local persistent identities default to `compaction: false` with `context_reset_threshold` defaulting to `context_guard_threshold` (0.80), so the save/refresh warning and `refresh_context` rollover fire without per-agent configuration; explicit `compaction: true` remains supported. Hosted persistent identities and ephemera default to `compaction: true`, and only local agents may disable compaction. When compaction is enabled, OpenCode's `agents.compaction.model` is pinned to `runtime/compaction` (local proxy) for local agents or the same `model_ref` for hosted backends, never an external free model. `agent.json` compaction changes update the desired runtime setting at a quiet boundary without cutting active tools.

![[how/does/proactive/context/rollover/work.md]]

Native recovery subscribes explicitly to OpenCode `session.error` and `session.execution.failed`, rather than scooping arbitrary message or tool errors. Tool execution outcomes never become inference failures, even when wrapped in an execution event. Both the worker observer and retained-output bridge use this contract. Sidecar escalation covers actual system breakage across local and hosted inference; it is not local-only. Actual inference refusals retain durable failure/exhaustion routing. Evidence: `native_events.py` and `tests/scheduler/test_native_error_events.py` cover direct observation and retained replay.

Terminal exhaustion always emits durable context.exhausted, independently of subscribers. agent.lifecycle receives it with identity/job, execution and transcript availability. Each identity/job gets a removable default respawn subscription installed once; deleting it does not suppress event creation or recreate the subscription.

Respawn is an ordinary subscription action. It requires the matching retired execution and available predecessor transcript, preserves identity/job origin, private knowledge, explicit holds and completed-effect evidence, and creates a new execution/session. read_previous_transcript exposes selected predecessor turns only to its owner/replacement; an explicit index or half-open span is mandatory in every format, and unfinished-input receipts contain metadata rather than implicit instruction bodies. Retired actors are refused. Ephemera keep their job address and private tree; target-only parent pause permits active-child exhaustion replacement, while `--hereditary` pauses, `stopped`/`deleted` parents, and explicit child holds remain preserved. Per-job lifecycle streams notify the parent independently of respawn.

Delivery packets and modes are frozen before admission; admitting receipts retry the same deterministic input after lost acknowledgements or controller restart. Subscription removal cancels pending deliveries, while already in-flight admission cannot be retracted. Runtime owns actual execution state; upper eligibility and control intents are separate policy.

Evidence: `test_event_lifecycle.py`, `test_lifecycle_hardening.py`, `test_nested_ephemera.py`, `test_context_control.py`, `test_context_rollover.py`, `cointos/lifecycle.py`, `cointos_scheduler/worker.py`.
