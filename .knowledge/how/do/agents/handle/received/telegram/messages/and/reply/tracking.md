---
status: green
revised_at: "2026-12-10T01:13:37+00:00"
---

`cointos/telegram_replies.py` is the single authority for tracking handled status and 10-minute escalation of received user Telegram messages (scoped to bound `telegram.message` deliveries for persistent identities; other streams are unaffected).

When a bound `telegram.message` event with an integer `message_id` is delivered to a persistent identity's model-facing subscription, `telegram_replies.track_delivery` records an unhandled `telegram_reply_state` entry in `events.sqlite3`.

Persistent identities mark received Telegram messages handled exclusively through the `reply` MCP tool (`reply({"message_ids": [142], "text": "..."})`). `message_ids` accepts a non-empty list of Telegram `message_id` integers or CointOS `evt_...` IDs. When `text` is supplied and non-empty, `reply` always publishes the user reply on `user.messages` (with idempotency key `id` support) even if those `message_ids` were already marked handled—only the handled-state transition is deduplicated and reported in `already_handled`, so calling `reply` for a fast acknowledgement and again with the substantive answer delivers both messages cleanly. Omitting `text` or passing an empty string (`text: ""`) marks the IDs handled without sending any message (`sent: null`), for example after replying via media, reaction, or another send path. Calling `send_message({"to": "user", ...})` or `telegram_*` tools alone never marks Telegram messages handled.

During `service.tick`, `telegram_replies.check_unhandled` checks active persistent identities for any Telegram message still unhandled past `telegram_reply_timeout_seconds` (default `600` seconds / 10 minutes). It emits one batched `agent.messages` / `message.sent` escalation event (`payload.kind = "telegram.unhandled_messages"`) to the owning identity listing the unhandled `message_id`s, `event_id`s, and ages, repeating at most once per timeout interval until handled. Stopped, paused, or deleted identities are skipped.

Evidence: `cointos/telegram_replies.py`, `cointos/service.py`, `cointos/mcp.py`, `cointos/tool_results.py`, `cointos/knowledge.py`, and `tests/cointos/test_telegram_replies.py`.
