---
status: green
revised_at: "2026-12-28T05:59:57+00:00"
---

Codex uses `python -m cointos.codex_mcp` to launch the shared `interactive_mcp` transport and cointos MCP tool catalog. OpenCode's `opencode_mcp` retains its installer and delegates session transport to the same owner. Codex registration uses `client:codex`, hosted locality, and `provider:openai` by default, taking `CODEX_THREAD_ID` when inherited or generating a process-session ID. OpenCode retains its own session key, provider default, and parent-server adoption. External IDs and temporary scratch-tree orientations carry the actual harness name.

Both harnesses expose identical external tool schemas, including `ack_event`: `session_info`, `list_identities`, `list_backends`, `get_provider_usage`, `list_metrics`, `list_streams`, `create_stream`, `configure_source`, `remove_source`, `list_sources`, `send_message`, `inbox`, `read_event`, `emit_event`, `subscribe_events`, `unsubscribe_events`, `list_subscriptions`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `control_ephemeral`, and `read_transcript`. Transcript reads require an explicit `index` or half-open `span:{start,end}` in every format; implicit and whole-history spans fail. Tokens are session-scoped and derived locally, so admin credentials never appear in Codex configuration. Existing sandbox visibility and provider/local-only disclosure rules remain in force, and Codex never adopts an OpenCode session merely because they share an OS parent.

Codex's `CodexBindings` uses host-supplied MCP `_meta.threadId`, or inherited `CODEX_THREAD_ID`, to register and route each thread independently. Its request-scoped token prevents a shared MCP process from conflating thread identities. Without a known thread ID it retains explicit inbox access and does not guess a recipient.

On the first tool call after reconnect, the replacement transport binds the supplied thread ID again. Each Codex registration returns a fresh `registration_id`. Both thread and process cleanup echo it so that a late disconnect from a superseded registration leaves the current session and its subscriptions intact. Legacy disconnects without this field remain unconditional. `tests/cointos/test_codex_integration.py` exercises overlapping transports with a simulated host. Live reconnect qualification still requires a fresh Codex session. The successful-rebind path emits no log line; a debug-level log at that bind point would make live qualification greppable (recommended follow-up, not implemented).

![[how/does/codex/event/steering/work.md]]

External sessions use the shared event-resource handler with their stable origin as owner, without creating a persistent identity. `session_info`, registration notices and fresh scratch orientations explain the native filesystem workflow and locate public knowledge. See [[how/do/agents/create/event/streams.md]] for the tool sequence, access controls and disconnect semantics.
