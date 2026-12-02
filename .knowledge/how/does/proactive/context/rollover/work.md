---
status: green
revised_at: "2026-12-02T05:51:14+00:00"
---

Persistent identities may set `context_reset_threshold` in `agent.json` to a finite float strictly between 0 and 1, typically with `compaction: false`. `lifecycle.maybe_rollover_context()` runs on scheduler `request.complete` and content-free `native.turn.complete` events. Workers publish the latter on matching-session `session.execution.succeeded` (the deployed Go OpenCode event), `session.idle`, or idle `session.status`, including native steers that have no scheduler request. A scheduler bridge also promotes retained workers' diagnostic output events; event IDs deduplicate observer and bridge publications. Workers without that retained output path need replacement or worker restart to acquire the new observer.

Rollover waits until no scheduler request is queued/running and owner-scoped engine telemetry reports no active generation. Usage is the greater of the latest scheduler receipt and native telemetry (`prompt_tokens`, or `last_cache_tokens + last_prefill_tokens`). Another owner's telemetry cannot trigger this identity. Percentages retain the full backend `context` denominator to agree with OpenCode. A separate safety ceiling subtracts configured backend `output` and reserves 4096 additional tokens for flush-prompt growth. At that ceiling, rollover skips the flush rather than waiting for an impossible successful flush. The configured reservation can be more conservative than the engine's actual per-request `max_tokens`.

Below the safety ceiling, crossing the configured threshold queues one pre-reset flush turn so the identity can save durable facts and open threads into its own knowledge tree. Completing that scheduler flush request retires the old instance, binds a fresh instance with configured compaction, and clears the reset marker. The fresh instance receives startup context and configured history on its next admitted input; creating it alone does not replay an unanswered native message.

The idle-only policy remains deliberate: a long native turn can exceed the threshold before yielding. Confirmed native context refusals use the scheduler's typed exhaustion and normal respawn path; lowering a scheduler-only threshold cannot reliably prevent them.

Evidence: `cointos/lifecycle.py`, `cointos/service.py`, `cointos_scheduler/native_events.py`, `cointos_scheduler/worker.py`, `tests/cointos/test_context_rollover.py`, `tests/scheduler/test_native_error_events.py`.
