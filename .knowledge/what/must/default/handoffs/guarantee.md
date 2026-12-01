---
status: green
revised_at: "2026-12-01T16:54:15+11:00"
---

Normal event-to-agent control flow must not contain designed-in abandon-and-wait branches. For every handoff—publication, outbox admission, native input, provider/tool execution, completion, lifecycle publication and parent notification—durable unfinished work needs one owner and a concrete automatic next action. Restart, a missed acknowledgement, a stale projection or an internal protocol discrepancy must not permanently strand that work or silently kill its consumer.

Audit the default branches themselves, including state checks, locks, returns and swallowed exceptions; do not restrict review to demonstrated transient external failures. Remove redundant handshakes, duplicate execution-state votes and manual-resume gates for internal uncertainty. Reconcile using scheduler receipts and canonical native state; preserve original request IDs and completed external effects rather than replaying them blindly. Actual user pause/stop/delete commands and required privacy/tool boundaries remain authoritative. Managed agents are autonomous and unmonitored: ordinary authorized knowledge access is pregranted and native human-input forms cannot remain waiting for an absent operator. The CointOS Scheduler's how/do/unattended/workers/avoid/interactive/prompts.md owns its native question/form handling.

Agent-facing tools must do what their names say. Waiting suspends until an event rather than returning a snapshot or asking the model to end a turn. Mutation tools return only useful IDs, accepted/state receipts or no content; they do not echo submitted text, archived inputs, configuration or startup prompts. Explicit read/query tools return their requested data. Preserve meaningful failures rather than hiding them behind success, and distinguish accepted publication from an external effect.

The implementation should be direct and readable. The user's request to quarter the code was explicitly hyperbolic: there is no line-count quota and no justification for minification or feature loss. Use isolated source-only Neon reviews and simulated providers. Coin logs, personal/work data and live private configurations must not be exposed to hosted code helpers. GPU inference is not the test strategy.

The scheduler integration, outbound transport and spawn owners specify the concrete recovery boundaries. This is the user's governing design requirement, not a claim that every live request has completed. The plan owns remaining diagnosis, deployment observation and verification.
