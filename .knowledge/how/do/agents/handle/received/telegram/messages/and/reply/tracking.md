---
status: green
revised_at: "2026-12-31T12:47:49+00:00"
---

User chat in CointOS uses backend-agnostic primitives — `reply`, `send_message`, handled tracking, `reply_to` threading, and burst consolidation — that work identically across Hub/dashboard-chat and Telegram so Telegram can be turned off with nothing lost. Backend-specific mechanisms keep explicit, distinct literal names:
- **Hub/dashboard-chat**: `mailbox:dashboard-chat`, CointOS `evt_...` IDs, `read_attachment`, and `attachments` on `reply`/`send_message`.
- **Telegram-specific**: `telegram_*` tools (`telegram_tools`, `telegram_download_file`, `telegram_<Method>`), integer Telegram `message_id`, `telegram.message` events, and `attachment_route`.

`cointos/reply_tracking.py` is the single canonical authority for tracking handled status and reply-timeout escalation of received user messages across both Hub/dashboard-chat (`mailbox:*`, notably `mailbox:dashboard-chat`) and bound `telegram.message` deliveries for persistent identities (`cointos/telegram_replies.py` is retained only as a backwards-compatible re-export shim; `telegram_reply_state` remains the SQLite object kind for storage continuity).

Desktop and Android dictation each use this mailbox contract. Group related fragments in a reply while retaining every event ID.

When a bound `telegram.message` event (integer `message_id`) or inbound `mailbox:*` user message (`agent.messages` / `message.sent` with `reply_via == publisher`) is delivered to a persistent identity's model-facing subscription, `reply_tracking.track_delivery` records an unhandled `telegram_reply_state` entry in `events.sqlite3`.

Persistent identities answer received user messages and mark them handled through the backend-agnostic `reply` MCP tool (`reply({"message_ids": [...], "text": "..."})`). Follow the two-step wake flow: (1) reply first via `reply`, and (2) delegate multi-step work via `spawn_ephemeral` (the turn-end maintenance pass records durable facts). `message_ids` accepts CointOS `evt_...` IDs (Hub/dashboard-chat or agent messages) or integer Telegram `message_id` values. For `mailbox:*` or worker `evt_` IDs, `reply` routes via `send_message` with `reply_to` (and optional `attachments` on `mailbox:dashboard-chat`) and marks all requested IDs handled once; standalone `send_message(to="mailbox:dashboard-chat", reply_to=...)` also marks `reply_to` handled. Omitting `text` or passing `text: ""` marks IDs handled silently. Calling `send_message({"to": "user", ...})` or `telegram_*` tools alone never marks Telegram messages handled.

Treat related user message bursts about the same in-flight task as one request: acknowledge the first promptly when work takes time, fold follow-ups into one consolidated `reply`, and silently mark incorporated follow-ups handled with `text: ""` before escalation.

During `service.tick`, `reply_tracking.check_unhandled` checks active persistent identities for any user message still unhandled past `reply_timeout_seconds` (falling back to `telegram_reply_timeout_seconds`; default `180` seconds / 3 minutes). It emits one batched `agent.messages` / `message.sent` escalation event (`payload.kind = "user_message.unhandled"`) listing the unhandled IDs and ages, repeating at most once per timeout interval until handled. Stopped, paused, or deleted identities are skipped.

**Event presentation flags & stream-declared delivery directives**

Managed headers show `handled=true` or `handled=false` after the publisher alongside the [[how/does/event/history/enter/agent/context.md]] timestamp. At rendering time, `reply_tracking.event_flags` reads the recipient's `telegram_reply_state` for delivery, rollover, exhaustion replacement, and history-inheriting child spawns. Delivery-time reply obligations are declared on the stream configuration (`delivery_directive` on `mailbox.dashboard-chat` and `telegram.*.inbox` streams, rendered per delivered message by `service.delivery_directive` for both live session injections and cold starts, with zero unread-counting logic in `context.packet`).

Evidence: `cointos/reply_tracking.py`, `cointos/telegram_replies.py`, `cointos/context.py`, `cointos/service.py`, `cointos/mcp.py`, `cointos/knowledge.py`, `tests/cointos/test_reply_tracking.py`, and `tests/cointos/test_telegram_replies.py`.
