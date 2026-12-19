---
status: green
revised_at: "2026-12-19T07:33:43+00:00"
---

Execution privacy defaults to diagnostics:true and completed_turns:"retain". diagnostics:false suppresses worker/server logs, native output observation, stored model chunks and transcript snapshots. Local operational model-state snapshots are permitted for retained sessions even with diagnostics disabled. They include token IDs and model state that encode prompt information, remain local, and are separate from diagnostic transcript copies. Explicit completed-turn discard disables completed cache snapshots. Required runtime inputs, metadata receipts and the canonical native store remain. completed_turns:"discard" requires diagnostics:false; at idle it removes a completed native session, creates a fresh session and emits session.rotated. Unfinished or stop-cancelled inputs remain recoverable; event history comes separately from the upper context packet.

With completed_turns:"retain", privacy.scrub_completed preserves the selected context_episodes anchor's text/context as required local operational input. Other completed request text/context/history and diagnostic output copies are removed with SQLite secure_delete enabled, which overwrites removed cells and overflow pages. A TRUNCATE checkpoint retires old WAL frames when readers permit. Runtime cleanup does not VACUUM the shared database after each turn: freed pages remain reusable without rewriting other identities' retained data. A pinned reader can delay checkpoint reclamation; this is not an unconditional physical-erasure guarantee while that reader remains. Native session deletion still checkpoints/vacuums its separate store.

When a cold episode replaces the anchor, the next cleanup reclaims the previous anchor. Diagnostics suppression must not erase the current anchor because recent continuation requires it. Explicit completed_turns:"discard" retains no completed anchor and intentionally rotates the native session after a turn. Active/exhausted native sessions remain necessary context. A stopped/exhausted private transcript can be exported through a temporary confined native server without persisting another transcript file.

`stream_log: false` suppresses chunk replay and instance text/reasoning streams, including for adopted workers via a controller-installed trigger. HTTP delivery, lifecycle, tool timing and turn-completed job results survive. Explicit jobs use their own result. Native sessions and transcript policy remain independent. Existing rows age out normally. Default true respects privacy.

Step state stays in memory. Health reads current workers’ per-session/request progress (one-second delta coalescing, immediate reasoning boundaries) and 30-second progress samples during unlogged inference.

Without saved chunks, repeat requests run inference again. Native tool effects remain canonical: the worker reconciles the native turn and completed tool results instead of replaying external effects. Stable inference fingerprints remain metadata; no receipt promises exactly-once external effects. Numeric usage/timings remain available without prompt/output text.

Backend/controller keys stay out of workers. Native /proc access is confined to required machine/self files. Intentionally saved station files and upper event/obligation retention belong to the event-layer privacy owner.

Evidence: cointos_scheduler/privacy.py, service.py and worker.py; generated policy, inference-recovery, private-native and context-continuation tests. tests/scheduler/test_private_scrub_storage.py checks actual state.sqlite3/WAL bytes after oversized request, transcript, native and output removal, preserves unfinished/unrelated records, and rejects VACUUM. The D8 policy test also inspects the actual state.sqlite3 filenames. Existing workers adopt this implementation only on replacement; how/do/scheduler/workers/adopt/code/updates.md owns that boundary.
