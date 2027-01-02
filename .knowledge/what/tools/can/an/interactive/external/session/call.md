---
status: green
revised_at: "2027-01-02T12:04:48+00:00"
---

Interactive OpenCode and Codex TUI sessions are registered as ephemeral records with `driver: "external"` and the synthetic parent `__interactive__`. "External" is the code label for harness sessions registered through the interactive transport, not a claim that they run outside CointOS.

`cointos/service.py` now exposes the shared `mcp.TOOLS` catalogue to these sessions, matching persistent agents, and routes every tool through the main dispatcher. The former external-branch allowlist is gone. Harness-specific overrides remain only where behavior differs: `session_info`, `list_identities`, `inbox`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `read_transcript`, `control_ephemeral` and `send_message`.

Applicable formerly excluded tools now use their shared handlers, with session-scoped ownership: `read_attachment` copies Hub attachments into the registered directory, `attachment_route`, `attachment_route_stop`, `attachment_status` and `attachment_retry` key rules and receipts by session id, `report_result` deduplicates per session, and `obligations` / `finish_obligation` use the session id. `revive_ephemeral` uses the shared handler for the session's owned children, and `read_previous_transcript` returns its normal no-authorized-transcript error because the session has no CointOS execution history.

Tools that require a persistent identity row or a managed runtime instance reject with an explicit capability reason instead of being hidden: `refresh_context`, `reset_context` and `complete_job` report that the harness owns session context and completion; `schedules`, `schedule_event`, `cancel_schedule`, `pause_schedule`, `resume_schedule` and `create_station` require a persistent identity; `report_evaluation` requires an assigned evaluation job; `set_priority` rejects setting the session's own priority but accepts an owned child id; `raise_alarm` rejects ephemeral callers.

See [[how/do/external/sessions/reply/to/dashboard/chat.md]] for reply routing and handled tracking. Evidence: `cointos/service.py` main `_tool` dispatch and `tests/cointos/test_opencode_integration.py::OpenCodeIntegrationTests::test_external_session_full_catalog_and_shared_handlers`, `test_external_session_reply_tool_sends_and_marks_handled` and `tests/cointos/test_codex_integration.py::CodexIntegrationTests::test_shared_catalog_bidirectional_messages_and_disclosure`.
