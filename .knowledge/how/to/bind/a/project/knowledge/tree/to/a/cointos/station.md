---
status: green
revised_at: "2026-12-16T17:00:43+00:00"
---

Managed CointOS agents and ephemeral children receive a `station:` knowledge root exclusively from their target station configuration (`service.station_binding` -> `knowledge.environment`). There is no per-spawn `configuration.knowledge_project` override.

Two station-level configurations bind a project's `.knowledge/` tree as `station:`:

1. **Dedicated project station (preferred for projects below a broad station):** register a separate station via `POST /stations` with `directory` set to the project directory containing `.knowledge/` and the same `forbidden_roots` and `tools` as the broader station, leaving the broader station untouched. Because `station_binding` defaults `project` to `station['directory']`, any child spawned on that station receives `<directory>/.knowledge` as `station:`.
2. **Station-level `knowledge_project`:** set `knowledge_project` on the station record to a project directory containing `.knowledge/` when the station's `directory` must stay broader. `station_binding` validates that `<knowledge_project>/.knowledge` exists and checks `grants.validate_station_config` against `protected_roots`.

Persistent identities can create a sub-station within any of their already-granted non-sandbox station directories directly via the `create_station` MCP tool (which inherits `forbidden_roots` and tool ceilings, enforces `protected_roots`, registers the station, and atomically grants it to `spawn_stations`). Operators can grant an existing station via `POST /identities/<id>/spawn-stations` (`{"station": "<id>"}` or `{"stations": [...]}`). Both sync `events.sqlite3` and `agent.json`, and `context.packet` compares only `EXECUTION_BINDING_FIELDS = ('id', 'station', 'backend')` so adding or updating `spawn_stations` never blocks event delivery or requires a restart.

Both configurations preserve the child's `local:` personal tree (`KT_MCP_PROJECT_DIR`), `parent:` grant (`parent_knowledge`), `KT_ACTOR` policy, `forbidden_roots`/`managed-deny-*` entries, `protected_roots`, and `kt` `deny`/`force-private` rules. Verified via real `kt-mcp` stdio JSON-RPC (`roots` and `read` on `station:`, `local:`, and `parent:`) against neutral temporary fixtures.
