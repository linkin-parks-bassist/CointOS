---
status: green
revised_at: "2027-01-02T11:51:54+00:00"
---

For an interactive OpenCode or Codex session (registered with `driver: "external"`), answer incoming Hub text or dictation with `reply(message_ids=["evt_..."], text="...")` or `send_message(to="mailbox:dashboard-chat", reply_to="evt_...", text="...")`. Both mark the received message handled for the session, route the reply to the conversation that sent the message (including an agent conversation), and preserve `reply_to` causation. The Hub checks that the reference belongs to this conversation. Interactive replies remain text only; attachments are rejected. The separate `to="user"` route publishes a proactive message to `user.messages`.

In `cointos/service.py`, the external branch of `_tool` exposes an explicit allowlist of tool schemas, including `reply` and `send_message`. `_reply_tool` is shared with persistent identities and uses the session id as the handled-tracking identity. The external Hub path calls `_hub_send` and marks handled unless `_skip_reply_mark` is set. See [[how/do/agents/handle/received/telegram/messages/and/reply/tracking.md]] for persistent identities and [[what/tools/can/an/interactive/external/session/call.md]] for the surrounding allowlist.

Evidence: `cointos/context.py` renders the hint, `cointos/chat_media.py` checks thread membership, and `tests/cointos/test_opencode_integration.py::OpenCodeIntegrationTests::test_external_session_reply_tool_sends_and_marks_handled` checks the tool catalogue, reply routing, handled state and agent-thread routing. `tests/cointos/test_voice.py::VoiceRoute::test_external_session_replies_in_own_dashboard_thread` checks the reply preview and rejection of another session's reference.
