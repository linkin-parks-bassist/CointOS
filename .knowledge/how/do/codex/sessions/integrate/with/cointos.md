---
status: green
revised_at: "2026-12-02T10:47:11+00:00"
---

Codex uses `python -m cointos.codex_mcp` to launch the shared `interactive_mcp` transport and cointos MCP tool catalog. OpenCode's `opencode_mcp` retains its installer and delegates session transport to the same owner. Codex registration uses `client:codex`, hosted locality, and `provider:openai` by default, taking `CODEX_THREAD_ID` when inherited or generating a process-session ID. OpenCode retains its own session key, provider default, and parent-server adoption. External IDs and temporary scratch-tree orientations carry the actual harness name.

Both harnesses expose identical external tool schemas, including `ack_event`: `session_info`, `list_identities`, `list_backends`, `list_streams`, `send_message`, `inbox`, `emit_event`, `subscribe_events`, `unsubscribe_events`, `list_subscriptions`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `control_ephemeral`, and `read_transcript`. Transcript reads require an explicit `index` or half-open `span:{start,end}` in every format; implicit and whole-history spans fail. Tokens are session-scoped and derived locally, so admin credentials never appear in Codex configuration. Existing sandbox visibility and provider/local-only disclosure rules remain in force, and Codex never adopts an OpenCode session merely because they share an OS parent.

Codex's `CodexBindings` uses host-supplied MCP `_meta.threadId`, or inherited `CODEX_THREAD_ID`, to register and route each thread independently. Its request-scoped token prevents a shared MCP process from conflating thread identities. Without a known thread ID it retains explicit inbox access and does not guess a recipient.

`cointos.codex_inbox` follows the addressed inbox SSE stream and publishes each event atomically to the existing `agent-mail` mailbox. The installed Codex `PostToolUse`/`UserPromptSubmit` hook injects those peer observations at a tool boundary. Cursor advancement follows publication; stable event IDs suppress replay even after hook claiming. A failed stream reconnects from its cursor. The local relay reads the existing local service credential; no admin token is added to Codex configuration or tool results. Endpoint filtering still uses the recipient's disclosure policy. OpenCode uses its separate native inbox plugin.

The current AoE session has a live relay explicitly bound to its already-running external identity, and a CointOS self-test was automatically received through the Codex hook. Updated MCP processes can establish relays automatically; automatic host-metadata binding is unit-tested but still needs verification after a live MCP reconnection. Existing MCP processes retain their loaded code. `inbox` remains available for deliberate inspection.

`tests/cointos/test_codex_integration.py` verifies Codex thread/provider metadata, matching complete tool schemas, bidirectional addressed messages, local-only event filtering, and independent disconnect. `tests/cointos/test_opencode_integration.py` preserves OpenCode registration and installer behavior. The installed `~/.codex/config.toml` registers `cointos` with the project venv and `codex_mcp` module.
