---
status: green
revised_at: "2026-12-28T07:52:10+00:00"
---

David wants to replace Telegram as his everyday client with a native-feeling phone and desktop app. Telegram stays usable in parallel throughout rollout.

David wants a ChatGPT-style conversation with each persistent agent and recursively nested job, tree navigation, dashboard graphs and scheduled events, and Android notifications. Hosted models may assist development. General remote access requires Tailscale and end-to-end encryption. David’s tailnet preview excludes dashboard administration and remains separate from the encrypted Android channel.

## One conversation system

Every frontend plugs into one opaque messaging abstraction. David and agents are addressable participants. Human chats, recursive job conversations and agent-to-agent exchanges use the same send, reply, history and resume operations. Only adapters know about mailboxes, Telegram IDs or future transports. The service owns authorization, address resolution, ordering and durable publication. Clients render projections and keep drafts and cursors. They never infer delivery from acceptance.

Use an opaque logical address, stable client operation ID, sender derived from credentials, recipient, body, optional reply event ID, server sequence and timestamp. A retry returns the original event. Preserve provider restrictions, parentage, holds and retention. The reply route belongs to the conversation. Never broadcast a private reply across adapters. Telegram can retain its own handling and escalation rules until an adapter proves equivalent semantics.

## Chat preview

`/dashboard/chat` requires dashboard authorization over loopback. The optional `chat_preview` Unix socket accepts only tailscaled with the configured HTTPS host and exact login. Both require same-origin writes. The browser preview caches only icons. Android uses the same projections inside [[how/to/pair/the/android/hub.md]]. Under that route, `GET agents` returns persistent roots and non-deleted jobs with titles, parent links and stable origins. The UI collapses inactive jobs. Browser chat shows each agent-to-agent message as a one-line row with sender, recipient, first-line preview and time. Opening the row reveals the full text in place. User and mailbox messages remain fully visible. `GET messages?to=ID` returns the newest 100 addressed messages in ascending sequence order within optional exclusive `after` and `before` bounds. History spans replacements and includes bound Telegram updates matched by reply-tracker event ID. In browser chat, **Load older messages** pages back from the oldest loaded sequence while preserving scroll position. The browser merges reconnect snapshots by sequence and fetches gaps between disjoint full windows. Transcripts stay separate. `GET stream[?to=ID]` pushes the roster and selected window via SSE, resetting on reconnect. Heartbeats never query storage. Enter sends, Shift+Enter adds a newline and drafts retain retry IDs in memory.

`POST /dashboard/chat/messages` accepts `{id,to,text}` and returns the accepted event ID. The service publishes to `agent.messages` as `mailbox:dashboard-chat`. The delivery brief tells agents to answer via `send_message` to that mailbox. Existing grants and sandbox rules still apply. `tests/cointos/test_chat.py` covers authorization, nested routing, replies and replay across replacement.

## Remaining phases and acceptance

1. Extract the common interface. Extend paging to native clients and add durable resume beyond the visible window. Test replacement, expiry, concurrent devices and offline retries. Keep transcript streaming separately permissioned.
2. Preserve automatic owner access for David’s single host per [[how/to/pair/the/android/hub.md]]. Before any wider rollout, review authentication, end-to-end encryption and revocation against a hostile relay. The current channel trusts the host’s Serve TLS terminator. Keep general dashboard administration local and avoid public listeners.
3. Extend the native Kotlin/Compose [[what/is/the/cointos/desktop/hub/design.md]] with schedule outcomes and content-free notifications. Keep message contents out of offline caches.
