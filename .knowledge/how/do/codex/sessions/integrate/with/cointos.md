---
status: green
revised_at: "2026-11-30T03:22:07+11:00"
---

Codex uses `python -m agent_events.codex_mcp` to launch the shared interactive_mcp transport and agent-events MCP tool catalog. OpenCode's opencode_mcp retains its installer and delegates session transport to the same owner. Codex registration uses client:codex, hosted locality and provider:openai by default, taking CODEX_THREAD_ID when inherited or generating a process-session ID. OpenCode retains its own session key, provider default and parent-server adoption. External IDs and temporary scratch-tree orientations carry the actual harness name.

Both harnesses expose identical schemas for session_info, list_identities, list_backends, list_streams, send_message, inbox, emit_event, spawn_ephemeral, ephemeral_status, control_ephemeral and read_transcript. Tokens are session-scoped and derived locally; admin credentials never appear in Codex configuration. Existing sandbox visibility and provider/local-only disclosure rules remain in force. Codex never adopts an OpenCode session merely because they share an OS parent.

The OpenCode cointos-inbox plugin additionally injects arriving messages into its conversation. The Codex stdio integration receives messages through explicit inbox calls; it does not install a queue bridge or claim automatic steering. An already-running Codex tool registry may require reconnection before a newly configured server becomes available.

Generated test_codex_integration.py verifies Codex thread/provider metadata, matching complete tool schemas, bidirectional addressed messages, local-only event filtering and independent disconnect. test_opencode_integration.py preserves OpenCode registration and installer behavior. The installed ~/.codex/config.toml registers cointos with the project venv and codex_mcp module. A live stdio MCP comparison returned identical schemas for all 11 tools, and a real Codex-session send_message to Cointelamateur received its matching ACK through inbox. The active conversation's tool registry still needs reconnection to expose a newly added server. Broader event-suite qualification is blocked by existing test drift: blocking-wait expects lifecycle kwargs without the current sock_read_timeout, and test_tool_events imports the removed tests.test_events path. The integration and adjacent MCP tests pass separately.
