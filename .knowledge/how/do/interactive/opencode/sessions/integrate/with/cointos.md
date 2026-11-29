---
status: green
revised_at: "2026-11-29T23:06:27+11:00"
---

Every interactive OpenCode session launches `agent_events.opencode_mcp` (registered as the `cointos` MCP server in `~/.config/opencode2/opencode/opencode.json`), which calls `POST /external_sessions` on `agent-events` (`127.0.0.1:4222`) to register itself as a temporary external ephemeral (`opencode_<session_id>`).

Registration creates a temporary private knowledge tree under `~/.local/state/agent-events/cointel/ephemera/<id>/.knowledge` whose `where/am/i.md` marks it as session-only scratch memory, and mints a session-scoped bearer token. Interactive sessions expose `session_info`, `list_identities`, `send_message`, `inbox`, `list_backends`, `list_streams`, and `emit_event`, can be discovered and messaged by non-sandboxed CointOS agents, respect `local_only` disclosure rules on hosted models, stay isolated from sandboxed agents, and call `POST /external_sessions/{id}/disconnect` on exit. Local GPU inference continues to share the scheduler via `agent_runtime.local_client`.

Evidence: `agent_events/external_sessions.py`, `agent_events/opencode_mcp.py`, `agent_events/service.py`, `agent_events/mcp.py`; `tests/events/test_opencode_integration.py`.
