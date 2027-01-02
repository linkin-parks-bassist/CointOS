---
status: green
revised_at: "2027-01-02T11:51:45+00:00"
---

Interactive OpenCode and Codex TUI sessions are registered as ephemeral records with `driver: "external"` and the synthetic parent `__interactive__`. "External" is the code label for harness sessions registered through the interactive transport, not a claim that they run outside CointOS.

`cointos/service.py` serves these sessions from the external branch of `_tool`, which exposes an explicit allowlist rather than the persistent-identity tool set. Allowed tools are `session_info`, `list_identities`, `list_backends`, `get_provider_usage`, `list_metrics`, `list_streams`, `create_stream`, `configure_source`, `remove_source`, `list_sources`, `send_message`, `reply`, `inbox`, `emit_event`, `ack_event`, `read_event`, `subscribe_events`, `unsubscribe_events`, `list_subscriptions`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `control_ephemeral` and `read_transcript`. `refresh_context` and `complete_job` are added only when the session is a standalone local job; `context_control.local_job` excludes `driver: "external"`, so they stay unavailable to TUI sessions.

The remaining catalog tools are intentionally filtered out: `schedules`, `schedule_event`, `cancel_schedule`, `pause_schedule`, `resume_schedule`, `create_station`, `reset_context`, `obligations`, `finish_obligation`, `report_result`, `report_evaluation`, `revive_ephemeral`, `set_priority`, `read_previous_transcript`, `read_attachment`, `raise_alarm`, `attachment_route`, `attachment_route_stop`, `attachment_status` and `attachment_retry`.

`reply` was previously omitted from the allowlist even though the shared brief advertised it; commit `3fb234ec` added it and routed it through the shared `_reply_tool`. See [[how/do/external/sessions/reply/to/dashboard/chat.md]] for reply routing and handled tracking. Evidence: `cointos/service.py` external `catalog` branch, `tests/cointos/test_opencode_integration.py::OpenCodeIntegrationTests::test_external_actor_tools_and_sandbox_visibility_boundary` and `tests/cointos/test_codex_integration.py::CodexIntegrationTests::test_shared_catalog_bidirectional_messages_and_disclosure`.
