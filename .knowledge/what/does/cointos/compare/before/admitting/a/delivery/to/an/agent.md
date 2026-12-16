---
status: green
revised_at: "2026-12-16T17:00:43+00:00"
---

`context.packet` compares only the actual execution-binding keys (`EXECUTION_BINDING_FIELDS = ('id', 'station', 'backend')`) between the recorded identity definition and the materialized `agent.json` resolved via `context.identity_directory` (which prefers the configured personal directory, then the private tree's parent, then the legacy identity folder). It refuses delivery with `agent execution binding changed on disk; explicitly rebind it before delivery` only when one of those three binding keys diverges.

Non-binding policy, grant, and metadata fields — including `spawn_stations` (also listed in `POLICY_FIELDS`), `publish`, `subscribe`, `agent_tools`, `priority`, and `NON_DURABLE_FIELDS` (`allowed_providers`, `local_only`, `disclosure_local_only`) — never gate or wedge delivery. `backend_access` remains the sole provider-grant authority and `backend_access.migrate` strips stale grant copies from `agent.json`.

Evidence: `cointos/context.py` (`EXECUTION_BINDING_FIELDS`, `POLICY_FIELDS`, `packet`), `cointos/backend_access.py` (`migrate`), `tests/cointos/test_state_audit.py` (`test_packet_survives_spawn_stations_and_metadata_drift_without_locking_up`), `tests/cointos/test_backend_access.py`, and `tests/cointos/test_create_station.py`.
