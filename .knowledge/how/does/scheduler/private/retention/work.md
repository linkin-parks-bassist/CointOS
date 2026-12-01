---
status: green
revised_at: "2026-11-26T07:18:45+11:00"
---

Execution privacy defaults to diagnostics:true and completed_turns:"retain". diagnostics:false suppresses worker/server logs, native output observation, stored model chunks and transcript snapshots. Required runtime inputs, metadata receipts and the canonical native store remain. completed_turns:"discard" requires diagnostics:false; at idle it removes a completed native session, creates a fresh session and emits session.rotated. Unfinished or stop-cancelled inputs remain recoverable; event history comes separately from the upper context packet.

With completed_turns:"retain", privacy.scrub_completed preserves the selected context_episodes anchor's text/context as required local operational input. Other completed request text/context/history and diagnostic output copies are removed, then runtime SQLite is checkpointed and vacuumed. When a cold episode replaces the anchor, the next cleanup reclaims the previous anchor. Diagnostics suppression must not erase the current anchor: recent continuation requires it. Explicit completed_turns:"discard" retains no completed anchor and intentionally rotates the native session after a turn. Native deletion likewise checkpoints/vacuums its store. Active/exhausted native sessions remain necessary context. A stopped/exhausted private transcript can be exported through a temporary confined native server without persisting another transcript file.

A private completed inference receipt has no diagnostic chunks to replay. Repeating its pure model request performs inference again instead of refusing recovery or recreating stored output. Native tool effects remain canonical: the worker reconciles the native turn and completed tool results rather than replaying external effects. Stable inference fingerprints remain metadata; no receipt promises exactly-once external effects. Numeric usage/timings remain available without prompt/output text.

Backend/controller keys stay out of workers. Native /proc access is confined to required machine/self files. Generated policy, inference-recovery and private-native tests verify absent diagnostic copies, database reclamation, retained unfinished work and private inference retry. Intentionally saved station files and upper event/obligation retention belong to the event-layer privacy owner.

Evidence: cointos_scheduler/privacy.py, service.py and worker.py; tests/test_inference_recovery.py, tests/test_context_continuation.py and private-retention tests. The generated continuation regression verifies the prior tool trace remains after private cleanup and a 56-second wake, then verifies superseded anchor removal after interval expiry.
