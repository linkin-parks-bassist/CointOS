---
status: green
revised_at: "2027-01-02T11:59:54+00:00"
---

Interactive OpenCode and Codex TUI sessions are registered as ephemeral records with `driver: "external"` and the synthetic parent `__interactive__`. "External" is the code label for harness sessions registered through the interactive transport, not a claim that they run outside CointOS.

`cointos/service.py` serves these sessions from a separate historical branch of `_tool`. Its allowlist began in `cc736332` as a registry of the handlers implemented in that branch, not as a capability or safety policy requested by the operator; later commits appended tools as handlers were added. The branch therefore does not provide the persistent-identity tool set.

Currently exposed tools are `session_info`, `list_identities`, `list_backends`, `get_provider_usage`, `list_metrics`, `list_streams`, `create_stream`, `configure_source`, `remove_source`, `list_sources`, `send_message`, `reply`, `inbox`, `emit_event`, `ack_event`, `read_event`, `subscribe_events`, `unsubscribe_events`, `list_subscriptions`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `control_ephemeral` and `read_transcript`. `refresh_context` and `complete_job` are added only when the session is a standalone local job; `context_control.local_job` excludes `driver: "external"`, so they stay unavailable to TUI sessions.

Tools absent from this parallel branch are `schedules`, `schedule_event`, `cancel_schedule`, `pause_schedule`, `resume_schedule`, `create_station`, `reset_context`, `obligations`, `finish_obligation`, `report_result`, `report_evaluation`, `revive_ephemeral`, `set_priority`, `read_previous_transcript`, `read_attachment`, `raise_alarm`, `attachment_route`, `attachment_route_stop`, `attachment_status` and `attachment_retry`. Most handlers in that list assume a persistent identity row or a runtime-managed job; `read_attachment` and attachment routing are absent mainly because the branch never wired them. [[what/is/the/plan.md]] records the planned unification with the shared catalogue and dispatcher.

`reply` was previously omitted from the allowlist even though the shared brief advertised it; commit `3fb234ec` added it and routed it through the shared `_reply_tool`. See [[how/do/external/sessions/reply/to/dashboard/chat.md]] for reply routing and handled tracking. Evidence: `cointos/service.py` external `catalog` branch, `tests/cointos/test_opencode_integration.py::OpenCodeIntegrationTests::test_external_actor_tools_and_sandbox_visibility_boundary` and `tests/cointos/test_codex_integration.py::CodexIntegrationTests::test_shared_catalog_bidirectional_messages_and_disclosure`.
