---
status: green
revised_at: "2026-12-16T12:20:26+00:00"
---

Managed CointOS agents and ephemeral children receive a `station:` knowledge root exclusively from their target station configuration (`service.station_binding` -> `knowledge.environment`). There is no per-spawn `configuration.knowledge_project` override.

Two station-level configurations bind a project's `.knowledge/` tree as `station:`:

1. **Dedicated project station (preferred for projects below a broad station):** register a separate station via `POST /stations` with `directory` set to the project directory containing `.knowledge/` and the same `forbidden_roots` and `tools` as the broader station, leaving the broader station untouched. Because `station_binding` defaults `project` to `station['directory']`, any child spawned on that station receives `<directory>/.knowledge` as `station:`.
2. **Station-level `knowledge_project`:** set `knowledge_project` on the station record to a project directory containing `.knowledge/` when the station's `directory` must stay broader. `station_binding` validates that `<knowledge_project>/.knowledge` exists and checks `grants.validate_station_config` against `protected_roots`.

To allow a persistent identity to spawn children on a newly registered station, add the station ID to that identity's `definition.spawn_stations` in `events.sqlite3`. Subsequent `spawn_ephemeral(..., station="<station-id>")` calls pick up the new station immediately without restarting the controller.

Both configurations preserve the child's `local:` personal tree (`KT_MCP_PROJECT_DIR`), `parent:` grant (`parent_knowledge`), `KT_ACTOR` policy, `forbidden_roots`/`managed-deny-*` entries, `protected_roots`, and `kt` `deny`/`force-private` rules. Verified via real `kt-mcp` stdio JSON-RPC (`roots` and `read` on `station:`, `local:`, and `parent:`) against neutral temporary fixtures.
