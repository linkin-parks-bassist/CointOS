---
status: green
revised_at: "2026-11-30T00:04:37+11:00"
---

Every interactive OpenCode session launches `agent_events.opencode_mcp` (registered as the `cointos` MCP server in `~/.config/opencode2/opencode/opencode.json`), which calls `POST /external_sessions` on `agent-events` (`127.0.0.1:4222`) to register itself as a temporary external ephemeral (`opencode_<session_id>`).

Registration creates a temporary private knowledge tree under `~/.local/state/agent-events/cointel/ephemera/<id>/.knowledge` whose `where/am/i.md` marks it as session-only scratch memory, and mints a session-scoped bearer token. Interactive sessions expose `session_info`, `list_identities`, `send_message`, `inbox`, `list_backends`, `list_streams`, `emit_event`, `spawn_ephemeral`, `ephemeral_status`, `control_ephemeral`, and `read_transcript` (`log`/`text`/`markdown`/`json`, respecting disclosure and sandbox boundaries), and call `POST /external_sessions/{id}/disconnect` on exit. Local GPU inference continues to share the scheduler via `agent_runtime.local_client`.

Provider-aware disclosure (`agent_events/disclosure.py`) supports `allowed_providers` alongside `local_only`: `cointelprofessional` allows `["local", "github-copilot"]` so GitHub Copilot agents can freely communicate with it, while `cointelpersonal` remains strictly `local_only` and sandboxed agents remain invisible and unmessageable. Popup viewer windows (`agent_runtime/viewer.py`, `agent_events/viewer_window.py`) disable OpenCode TUI tabs (`tabs.mode="off"`), isolate `XDG_STATE_HOME`, and open dedicated `gnome-terminal --window --hide-menubar` windows, and auto-open on standalone ephemeral spawns when `viewer_profile` is configured (`popup: false` opts out).

Evidence: `agent_events/external_sessions.py`, `agent_events/opencode_mcp.py`, `agent_events/disclosure.py`, `agent_events/service.py`, `agent_runtime/viewer.py`; `tests/events/test_opencode_integration.py`.
