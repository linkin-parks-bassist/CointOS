---
status: green
revised_at: "2026-12-02T13:15:45+00:00"
---

Messages are durable events with authenticated sender, recipient, original text, operation identity and optional reply_to/causation. send_message targets an existing nondeleted identity, a retained job handle, user or mailbox:NAME. Paused/stopped identity recipients accept a durable event while their hold prevents execution; publication does not resume them. Retried operation IDs replay identical content and reject conflicts.

Managed identity/job recipients use agent.messages/message.sent with filtered subscriptions. Matching and delivery use the same pipeline as file, timer and transport events: one deterministic POST /instances/ID/inputs, carrying the event context and resolved inject/queue policy. Runtime sees generic inputs rather than message-specific delivery semantics. Defaults and immediacy are owned by how/do/agents/handle/live/events/and/context/exhaustion.md.

External Codex recipients instead consume the addressed SSE inbox through native active-turn steering; [[how/does/codex/event/steering/work.md]] owns acceptance, retries and the no-queue contract.

inbox returns the caller's addressed events after a sequence cursor. Ephemera see only their own job's execution aliases, never their parent's inbox. Exhaustion replacement retains the stable job address and rewires subscriptions to its successor. Retired execution credentials are refused. A completed execution stays terminal and its credentials stay revoked. A new parent message to its retained job handle automatically creates or follows a revival successor with the retained conversation, then delivers normally. Explicit holds and retention/deletion still apply; how/do/completed/ephemeral/jobs/revive.md owns the transition. Waiting jobs remain live recipients. The mandatory parent-message subscription survives stream unsubscription until dissolution; inactive identity holds still retain receipts.

user publishes user.messages for an authorized sink. Registered mailbox:NAME publishes mailbox.NAME; agents cannot read mailboxes or impersonate clients. Administration uses GET/POST mailboxes/NAME/messages. Use send_message({"to":"user","text":"..."}) for an intended Telegram text reply when that sink is configured. Ordinary final assistant text stays internal. Publication alone is not an external receipt; sink bindings and at-least-once effect handling belong to how/do/outbound/transports/work.md.

Ordinary jobs publish completion/cancellation/exhaustion results to agent.jobs and revisioned transitions on their per-job lifecycle stream; ephemeral_status follows replacement chains. Evaluators publish only the policy-approved derived event. Acceptance, native admission, consumption and effects remain distinct. tests/test_events.py covers attribution and isolation; tests/test_event_lifecycle.py verifies uniform message/file delivery and stable job addresses; tests/test_integration.py exercises actual native admission with generated data.
