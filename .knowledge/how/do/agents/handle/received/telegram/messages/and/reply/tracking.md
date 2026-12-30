---
status: green
revised_at: "2026-12-31T00:00:00+00:00"
---

User chat in CointOS uses backend-agnostic primitives — `reply`, `send_message`, handled tracking, `reply_to` threading, and burst consolidation — that work identically across Hub/dashboard-chat and Telegram so Telegram can be turned off with nothing lost. Backend-specific mechanisms keep explicit, distinct literal names:
- **Hub/dashboard-chat**: `mailbox:dashboard-chat`, CointOS `evt_...` IDs, `read_attachment`, and `send_message` `attachments` (`attachments:[{path:"/granted/file.png"}]`).
- **Telegram-specific**: `telegram_*` tools (`telegram_tools`, `telegram_download_file`, `telegram_<Method>`), integer Telegram `message_id`, `telegram.message` events, and `attachment_route`.

`cointos/telegram_replies.py` is the single authority for tracking handled status and 10-minute escalation of received user messages across both Hub/dashboard-chat (`mailbox:*`, notably `mailbox:dashboard-chat`) and bound `telegram.message` deliveries for persistent identities. The internal names (`cointos/telegram_replies.py`, `telegram_reply_state`, `telegram_reply_timeout_seconds`, and `telegram.unhandled_messages`) are interim legacy Telegram-named identifiers that apply uniformly to both backends.

When a bound `telegram.message` event (integer `message_id`) or inbound `mailbox:*` user message (`agent.messages` / `message.sent` with `reply_via == publisher`) is delivered to a persistent identity's model-facing subscription, `telegram_replies.track_delivery` records an unhandled `telegram_reply_state` entry in `events.sqlite3`.

Persistent identities answer received user messages and mark them handled through the backend-agnostic `reply` MCP tool (`reply({"message_ids": [...], "text": "..."})`). `message_ids` accepts a non-empty list of CointOS `evt_...` IDs (Hub/dashboard-chat or agent messages) or Telegram-specific integer `message_id` values. For a dashboard (`mailbox:*`) or worker `evt_` addressed to the caller, a nonempty `reply` routes via `send_message` to the original publisher with that event as `reply_to` and marks all requested `message_ids` handled once in `telegram_reply_state` (standalone `send_message(to="mailbox:dashboard-chat", reply_to=...)` also marks `reply_to` handled). The dashboard projects replies addressed to workers only on the worker page. Send separate replies to different conversations. Telegram replies publish on `user.messages` even after an ID is handled, so a follow-up can deliver the substantive answer. Reuse `id` only for an unchanged retry. Omitting `text` or passing an empty string (`text: ""`) marks the IDs handled silently without sending any message (`sent: null`), for example after replying via media, reaction, or another send path. Calling `send_message({"to": "user", ...})` or `telegram_*` tools alone never marks Telegram messages handled.

Treat related user message bursts about the same in-flight task (on Hub/dashboard-chat or Telegram) as one request rather than acknowledging every individual message. Acknowledge the first message promptly when work takes time (an immediate complete answer counts), fold follow-ups into one consolidated `reply` passing all relevant `message_ids`, and acknowledge again only when a genuinely new question, correction, or constraint warrants it (skip extra acknowledgements when unsure). For long tasks, silently mark incorporated follow-ups handled with `reply({"message_ids": [...], "text": ""})` before the 10-minute escalation while retaining the substantive obligation. This is pure guidance over the existing `reply` tool and requires no transport debounce or new controller state.

The live cointel profile disables the `cointelamateur.outbox`, `cointelpersonal.outbox` and `cointelprofessional.outbox` subscriptions so `user.messages` reaches Hub without Telegram mirroring. This does not disable inbound sources or explicit provider tools.

During `service.tick`, `telegram_replies.check_unhandled` checks active persistent identities for any user message still unhandled past `telegram_reply_timeout_seconds` (default `600` seconds / 10 minutes). It emits one batched `agent.messages` / `message.sent` escalation event (`payload.kind = "telegram.unhandled_messages"`) to the owning identity listing the unhandled `message_id`s, `event_id`s, and ages, repeating at most once per timeout interval until handled. Stopped, paused, or deleted identities are skipped.

**Event presentation flags**

Managed headers show `handled=true` or `handled=false` after the publisher alongside the [[how/does/event/history/enter/agent/context.md]] timestamp. Handled messages remain eligible for history. At rendering time, `telegram_replies.event_flags` reads the recipient’s `telegram_reply_state` for delivery, rollover, exhaustion replacement and history-inheriting child spawns. Archived JSON stays unchanged.

`context.brief` sorts supplied flags by key and skips null values. The separate interactive renderers in `codex_inbox.py` and `opencode_inbox_plugin.mjs` show timestamps but omit flags.

Evidence: `cointos/telegram_replies.py`, `cointos/service.py`, `cointos/mcp.py`, `cointos/telegram_api.py`, `cointos/tool_results.py`, `cointos/knowledge.py`, and `tests/cointos/test_telegram_replies.py`.
