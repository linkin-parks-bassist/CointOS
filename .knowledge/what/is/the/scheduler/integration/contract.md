---
status: green
revised_at: "2026-12-01T16:00:40+11:00"
---

CointOS uses authenticated `cointos_scheduler.client` HTTP rather than scheduler/session internals. The CointOS Scheduler owns execution lifecycle; what/owns/execution/lifecycle/state.md defines that authority. CointOS owns identity eligibility, holds, grants, subscriptions, durable admission and semantic outcomes. Desired identity state is not another execution-state vote. Atomic GET /instances/ID/status supplies phase, revision and requests; absence is HTTP404 and unavailable status is unknown.

Identity creation, creation recovery and persistent replacement probe canonical execution status before regenerating a create binding. A known execution is adopted even when current station/tool configuration differs. Only HTTP404 proves absence; unavailable or rejected status never authorizes deleting an admitted identity. Cleanup after a create rejection requires fresh confirmed absence.

Identity desired state and ordered control intent commit together. CointOS operation IDs remain local and stable; scheduler command IDs are separately scoped by execution, authority and operation. Legacy unacknowledged controls reconcile matching canonical state plus the authority watermark before rekeying, avoiding duplicate resume. Lost acknowledgements stay pending. Newer explicit controls supersede older pending controls. Self wait/completion cannot supersede a parent hold; pending parent resume survives until ordered reconciliation. Stale-sequence refusal queries status?authority=AUTHORITY and rebases only the latest desired intent above both watermarks. Authority is never dropped. Deleted identities and newer holds override old retries. GET controls exposes intent receipts separately from current execution status; completion includes result text in the receipt fingerprint.

Events, messages and lifecycle notifications use POST /instances/ID/inputs with inject/queue policy. Delivery freezes request and recipient for recovery across execution replacement; canonical acceptance prevents duplicate admission after lost acknowledgement.

Capabilities include execution_protocol:2, inject/queue, context-v1, execution_status_versions:[1] and control_protocol:1; additive compatible declarations are accepted. Context carries personal startup, selected history and factual events. Historical imports create no requests. New event jobs specify lifetime:job, completion:explicit, remaining idle after native turns. waiting/awaiting_event remains wakeable, distinct from pause; the ephemeral waiting/completion owner defines tools and outcomes.

POST identities/ID/binding (also /backend) takes stable id/backend and optional registered station. Validate grants, locality, knowledge roots and eligible state before stopping. Active idle, paused and stopped identities can retain their native session. Queued work survives stop/bind/restore; running/interrupted/failed inputs require resolution. Before the first stop, the applying receipt freezes the exact scheduler binding payload and its root/execution/operation-scoped ID. Lost acknowledgements retry that payload without rebuilding changed station configuration. Transient failures retain retry evidence; rejection restores the appropriate hold. A newer user hold wins.

Lifecycle-push-v1 consumes durable SSE facts by cursor. Observe affected jobs before committing cursors so failures replay; reconnect catches up. Background retry targets errored owners. Older scheduler versions retain polling compatibility. Discontinuation, exhaustion and death become ordinary lifecycle events; subscriptions own optional replacement.

Evidence: execution.py, service.py, lifecycle.py and generated control-namespace, binding-namespace, execution recovery, station rebind, delivery recovery and native push-pipeline tests. Mechanism tests establish neither model judgment nor sustained provider reliability.
