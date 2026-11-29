---
status: green
revised_at: "2026-11-29T22:16:52+11:00"
---

Standalone scheduled ephemeral tasks run on a timer (`at`, `daily`, `cron`, or `every_seconds`) without requiring an owning persistent identity. Manage them via `GET/POST /scheduled_jobs`, `POST /scheduled_jobs/{id}/pause`, `POST /scheduled_jobs/{id}/resume`, and `DELETE /scheduled_jobs/{id}`.

Each record binds directly to a `station`, a `backend` (including discovered OpenCode models such as `github-copilot/gemini-4-neon`), a `brief`, and an optional `notify_identity`. `local_only` stations still refuse hosted backends. Pausing or deleting a standalone job disables its timer source and cancels pending deliveries independently of any persistent identity.

Persistent identities calling `schedule_event` can also pass `spawn: true` with optional `backend`, `station`, `instructions`, and `notify_parent` to launch an ephemeral directly on each trigger without waking the persistent identity, and can pause/resume individual schedules with `pause_schedule` and `resume_schedule`.

Evidence: `agent_events/scheduled_ephemera.py`, `agent_events/service.py`, `agent_events/mcp.py`; `tests/events/test_scheduled_ephemera_and_sources.py`.
