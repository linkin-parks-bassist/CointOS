---
status: green
revised_at: "2026-12-08T01:06:01+00:00"
---

`context.packet` reads the identity's materialized `agent.json` and refuses the delivery with `agent execution binding changed on disk; explicitly rebind it before delivery` when its non-policy fields differ from the recorded definition. A refusal leaves the delivery `pending` with that error; the loop retries on later ticks, so a permanent divergence retains every event for that identity.

Excluded from the comparison: `POLICY_FIELDS` (persona context, event_history, delivery modes, compaction, continuation_seconds, context_reset_threshold, child_instructions, release_orientation_to_children, startup_knowledge) and `NON_DURABLE_FIELDS` (`allowed_providers`, `local_only`, `disclosure_local_only`). `backend_access` is the sole provider-grant authority, so those grant copies never affect execution and cannot gate delivery. `backend_access.migrate` also removes them from existing `agent.json` files.

Evidence: `cointos/context.py` `packet`, `cointos/backend_access.py` `migrate`; `tests/cointos/test_state_audit.py` and `tests/cointos/test_backend_access.py` cover a stale grant copy being ignored, a real station change still raising, and migration stripping the copies. Incident `health_cc7ef8de5cb459e92a137592` was caused by a grant copy left in `cointelprofessional/agent.json` after the grant consolidation.
