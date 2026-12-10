---
status: green
revised_at: "2026-12-10T19:44:30+00:00"
---

`cointos/mcp.py` assigns `send_message` a stable operation ID before transport. During connection loss or a structured retryable HTTP `503` (`code='scheduler_unavailable', retryable=True`, returned by `cointos/service.py` when the scheduler temporarily refuses connections rather than an opaque `500`), it retries that same body and ID with exponential delay inside a ten-second window without bypassing real holds. CointOS's existing publication receipt returns the original event if the first attempt committed before the connection dropped; retry does not create a second message. A failed reconnect reports the transport error. Unrelated mutating tools do not acquire automatic ambiguous-result replay.

Before this repair, only a connection that failed before reaching the controller was retried. A dropped response surfaced directly as `Remote end closed connection without response`; this describes transport loss, not a policy decision. A screenshot alone does not establish whether a particular gap was a controller restart or another transport interruption.

`wait_for_events` has its own existing durable wait reattachment: stable call ID, no wait timeout, and no model generation until admission. Catalog discovery uses `search({query:...})` supplied inside native execute, followed by the returned exact tool path. There is no `cointos.search` MCP tool.

Evidence: `tests/cointos/test_mcp_refresh.py`, `tests/cointos/test_nested_ephemera.py`, publication replay checks, and `test_blocking_wait.py`. Running MCP bridge processes load this change on restart; changing controller code alone does not reload their Python modules.
