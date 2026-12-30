---
status: green
revised_at: "2026-12-30T19:33:41+00:00"
---

Android Hub, GTK4 Hub and browser chat share the CointOS dashboard chat mailbox. Telegram remains a separate working transport with its own [[how/do/agents/handle/received/telegram/messages/and/reply/tracking.md]]. A shared history view does not broadcast replies across transports.

## Conversation contract

Routes below are relative to /dashboard/chat. Android carries logical requests inside the paired channel described in [[how/to/pair/the/android/hub.md]]. GTK uses the local dashboard. Browser access uses the authorized local session or the configured owner’s Tailscale HTTPS preview. Writes require matching origin.

- GET agents returns the roster with parent links and stable job origins. History follows replacements through the origin rather than treating each execution as a new conversation.
- GET messages?to=ID returns up to 100 messages in ascending server sequence, selecting the newest within exclusive after and before bounds. In `cointos/service.py`, the server sets `user_only=True` for history and live chat, so browser, GTK and Android threads all exclude exchanges between agents. Bound Telegram updates can appear through the reply tracker. [[how/do/live/transcript/pages/work.md]] describes the separate execution view.
- GET stream supplies a reset snapshot followed by updates. The paired stream requires a selected target and omits the roster. A removed address ends that selection. Android and GTK retain a live window of up to 100 messages. Browser chat can page backwards with Load older messages and fill reconnect gaps.
- POST messages takes a client operation id, target to and message content, with optional attachments and reply_to. The service publishes as mailbox:dashboard-chat and returns the accepted event ID. An unchanged retry reuses its operation ID. Changed content or a different target requires a new ID. Acceptance confirms publication, not delivery or a reply. See [[how/to/send/files/to/hub/chat.md]].

## Client state

Browser chat stores drafts and reading positions in separate localStorage collections of up to 50 conversations each. It restores the saved position by sequence and offset. GTK keeps drafts and retry state in memory. Android retains recent messages in its private [[how/does/android/hub/cache/conversations.md]]. Typed drafts stay in memory, while [[how/does/the/android/hub/composer/work.md]] describes the persistent dictated-message queue. Android’s opt-in notifications show recent message content.
