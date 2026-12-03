---
status: green
revised_at: "2026-12-03T00:44:30+00:00"
---

The original failure was detected and delivered, but the diagnostic's own model bootstrap failed through the same OpenAI connection. Detection did not establish a working responder.

On 3 December 2026 at 09:14:01 AEDT, Mosjul execution `event_8d70971e0d06dd2395cc726afeb4c51c` emitted scheduler `native.error` revision 1208837 with `reason:access_refused` and `retrying:false`, followed by `inference.failed`. An older recovery path then overwrote the cause with a generic retry and repeated empty recovery turns. The execution was paused at 09:14:25.

At 09:14:02, the sidecar recorded local event `health_5f80a6fcdbce8d2ce7ab7552` (`inference.failure`) for this execution. At 09:14:03 it launched diagnostic scope `cointos-health-diag-health_5f80a6fcdbce8d2ce7ab7552.scope`, PID 2569873. Its retained log `~/.local/state/cointos-health/diag-logs/1796249643-inference_failure.log` contains only 84 bytes: the expired/revoked sign-in error. It contains no tool call, diagnosis, repair or escalation. Both diagnostic and escalation model preferences were OpenAI Sol; the old launcher invoked the pinned model directly without router qualification. Reaping a failed bootstrap did not retry that incident.

The original lifecycle events also reached Mosjul's ordinary parent subscription: accepted deliveries on `agent.lifecycle.event_8d70971e0d06dd2395cc726afeb4c51c` targeted Vedros's interactive execution. The health event was mirrored to `system.health`. Accepted receipts establish transport acceptance, not that a model read or acted on them.

Mosjul subsequently resumed in its original native session after selected-account credential repair and explicit stop/resume. Nineteen successful native tool calls and its explicit completed result establish recovery. Its request's cancellation is normal explicit job completion behavior.

Current first-response fallback and the sidecar's routed diagnostic bootstrap are owned by how/does/the/model/router/recover/from/an/unusable/first/response.md; the expiry wording alone never proved David's sign-in had expired.
