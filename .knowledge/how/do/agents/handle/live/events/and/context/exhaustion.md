---
status: green
revised_at: "2026-11-25T17:32:49+11:00"
---

Live-event handling defaults to inject into the retained session; queue is an explicit alternative. Resolution order is subscription delivery_mode, agent.json stream_event_delivery[stream], stream delivery_mode, agent event_delivery, then inject. Messages use this same event pipeline and generic runtime inputs endpoint.

Local streaming inference yields during reasoning or ordinary output when a newly admitted input is observed. Partial assistant content is retained and event text is inserted without an extra task-switch directive. Tool-call fragments and their output protocol are protected. Native steer supplies safe admission; runtime stream yielding adds the immediate local interruption. Hosted requests wait for the provider response boundary. Compaction generation is atomic. Generated native tests establish local text/reasoning interruption before natural completion, partial-trace retention, protected tool fragments and hosted boundary behavior; dedicated GPU latency/performance remains unqualified.

Native compaction defaults on for both locations. Only local agents may disable it; hosted false is rejected. agent.json compaction changes update the desired runtime setting; the worker applies changes by reopening the retained session at a quiet boundary, without cutting active tools.

Terminal exhaustion always emits durable context.exhausted, independently of subscribers. agent.lifecycle receives it with identity/job, execution and transcript availability. Each identity/job gets a removable default respawn subscription installed once; deleting it does not suppress event creation or recreate the subscription.

Respawn is an ordinary subscription action. It requires the matching retired execution and available predecessor transcript, preserves identity/job origin, private knowledge, explicit holds and completed-effect evidence, and creates a new execution/session. read_previous_transcript exposes the predecessor and unfinished admitted inputs only to its owner/replacement. Retired actors are refused. Ephemera retain their original job address and private job tree without acquiring a persistent identity. Per-job lifecycle streams notify the parent of exhaustion independently of whether respawn is subscribed; the spawn owner governs those ordinary subscriptions.

Delivery packets and modes are frozen before admission; admitting receipts retry the same deterministic input after lost acknowledgements or controller restart. Subscription removal cancels pending deliveries, while already in-flight admission cannot be retracted. Native acceptance is distinct from model consumption and external effects.

Runtime owns actual execution state; upper eligibility and control intents are separate policy. The runtime integration owner defines atomic snapshots, ordered commands and unknown-state handling.

tests/test_event_lifecycle.py covers uniform delivery, overrides, subscriber-independent events, idempotent replacement, retired actor access, holds, missing transcripts and job replacement. The runtime's native compaction and injection tests use generated providers. Actual hosted Amateur binding is owned by how/to/migrate/cointel/amateur.md.
