---
status: green
revised_at: "2026-12-16T10:04:04+00:00"
---

Standalone scheduled ephemeral tasks run on a timer (`at`, `daily`, `cron`, or `every_seconds`) without requiring an owning persistent identity. Manage them via `GET/POST /scheduled_jobs`, `POST /scheduled_jobs/{id}/pause`, `POST /scheduled_jobs/{id}/resume`, and `DELETE /scheduled_jobs/{id}`.

Each record binds directly to a `station`, a `backend` (including discovered OpenCode models such as `github-copilot/gemini-4-neon`), a `brief`, and an optional `notify_identity`. `local_only` stations still refuse hosted backends. Pausing or deleting a standalone job disables its timer source and cancels pending deliveries independently of any persistent identity.

Persistent identities calling `schedule_event` can also pass `spawn: true` with optional `backend`, `station`, `instructions`, and `notify_parent` to launch an ephemeral directly on each trigger without waking the persistent identity, and can pause/resume individual schedules with `pause_schedule` and `resume_schedule`. An explicit `backend` must be an ID from `runtime('backends')`; omitting it or passing `auto` stores no explicit selection and routes to the configured local default when the trigger launches the ephemeral. Provider-restricted identities are still checked for explicit backends, and spawn-time station/parent policy applies to the resolved default.

Evidence: `cointos/scheduled_ephemera.py`, `cointos/service.py`, `cointos/mcp.py`; `tests/cointos/test_scheduled_ephemera_and_sources.py`, `tests/cointos/test_autonomous_audit_fixes.py`.
