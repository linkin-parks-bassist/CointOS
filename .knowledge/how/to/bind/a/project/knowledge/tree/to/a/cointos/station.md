---
status: green
revised_at: "2026-12-16T12:26:48+00:00"
---

Managed CointOS agents and ephemeral children receive a `station:` knowledge root exclusively from their target station configuration (`service.station_binding` -> `knowledge.environment`). There is no per-spawn `configuration.knowledge_project` override.

Two station-level configurations bind a project's `.knowledge/` tree as `station:`:

1. **Dedicated project station (preferred for projects below a broad station):** register a separate station via `POST /stations` with `directory` set to the project directory containing `.knowledge/` and the same `forbidden_roots` and `tools` as the broader station, leaving the broader station untouched. Because `station_binding` defaults `project` to `station['directory']`, any child spawned on that station receives `<directory>/.knowledge` as `station:`.
2. **Station-level `knowledge_project`:** set `knowledge_project` on the station record to a project directory containing `.knowledge/` when the station's `directory` must stay broader. `station_binding` validates that `<knowledge_project>/.knowledge` exists and checks `grants.validate_station_config` against `protected_roots`.

To allow a persistent identity to spawn children on a newly registered station, materialize the station in both places: add the station ID to the identity's `definition.spawn_stations` in `events.sqlite3` and add the same top-level `spawn_stations` value to `identities/<id>/agent.json` (2-space JSON). Delivery compares the recorded definition with `agent.json` on every non-policy field and wedges pending deliveries with `agent execution binding changed on disk; explicitly rebind it before delivery` if a durable field such as `spawn_stations` is changed only in the store. Pending deliveries retry on the next tick once both agree; no restart is needed. Confirm the definition and `agent.json` match on all non-policy fields before relying on dispatch.

Both configurations preserve the child's `local:` personal tree (`KT_MCP_PROJECT_DIR`), `parent:` grant (`parent_knowledge`), `KT_ACTOR` policy, `forbidden_roots`/`managed-deny-*` entries, `protected_roots`, and `kt` `deny`/`force-private` rules. Verified via real `kt-mcp` stdio JSON-RPC (`roots` and `read` on `station:`, `local:`, and `parent:`) against neutral temporary fixtures.
