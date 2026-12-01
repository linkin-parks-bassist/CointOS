---
status: green
revised_at: "2026-12-01T17:22:46+11:00"
---

An MCP outage can leave a silent gap rather than a visible failure. The agent keeps receiving and processing events, but `send_message` and the other CointOS tools are absent, so requests complete normally and health can look fine while no reply reaches the user. The agent's own transcript may record that the cointos namespace or send_message was unavailable.

Do not read an identity's private logs, event history or transcripts directly. Task the affected identity through an `agent.messages` event from the operator. Name the outage window and tell it to inspect its own retained event history and native transcripts, including the previous execution, then send every outstanding reply with `send_message` without repeating messages already delivered. If an earlier recovery request was too narrow, say so explicitly so it revisits the full retained window.

Verify recovery through metadata only: delivery status, request state, MCP health and the count of accepted transport effects. The affected identity owns the content of what it recovered. A repaired binding does not replay work the agent already processed without tools; recovery is a separate task, and `how/to/repair/an/mcp/binding/that/still/uses/old/environment/names.md` owns the preceding repair.
