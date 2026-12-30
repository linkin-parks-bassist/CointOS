---
status: green
revised_at: "2026-12-30T10:37:06+00:00"
---

Use [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] as the shared messaging contract. Android presentation follows [[what/is/the/cointos/desktop/hub/design.md]].

1. Select an agent or nested job from /dashboard/chat/agents. Keep the stable origin internal. Show the human name, status and supervising agent. Show holds before sending. Give archived jobs a clear explanation of possible successor creation. Follow server replacement links rather than treating a new execution as a new conversation.
2. Show the latest 100 addressed events from /dashboard/chat/messages?to=ID. Label publisher → recipient and time on each group. Keep other agents' exchanges distinguishable from David's messages. The current projection can map a bound Telegram update to the dashboard mailbox; accurate channel badges need explicit source metadata. Link to event detail where authorized. Android Hub's Transcript toggle pages backward 30 retained messages at a time from the scheduler's current execution and displays tool calls, results and thinking markers. Switching back preserves the chat draft. Browser chat has no transcript route.
3. Pin a composer below the timeline. Enter sends and Shift+Enter inserts a newline in the full design. Keep in-memory drafts by address. Post {id,to,text?,attachments?} to /dashboard/chat/messages with the matching HTTPS Origin on Tailscale or loopback Origin locally. The durable publisher is mailbox:dashboard-chat. Keep the operation ID on uncertain retry and create another for changed content. Keep the accepted event ID internal and distinguish acceptance from admission, transport confirmation and a reply. Sending does not release holds.
4. The live design uses /dashboard/chat/stream?to=ID. Replace the visible window on reset, merge later events by ID and sequence, and stop on removed. Ignore late frames after selection changes. Show a new-message count instead of stealing scroll while David reads older entries. Expose gaps when history exceeds the window until the shared service supports paging.
5. For "Ask about this leaf", preview the exact selected text, revision and recipient before insertion. Respect disclosure and provider policy. Never send a whole root implicitly.

![[how/to/send/files/to/hub/chat.md]]

![[how/does/the/android/hub/composer/work.md]]

The selected Android page follows encrypted SSE while resumed. Reconnecting restores the most recent 100 messages before deltas. Changing selection or leaving the foreground cancels the connection. Manual sync remains available. While backgrounded, Android Hub notifies David of incoming operator messages per ![[how/does/the/android/hub/background/message/notification/work.md]]. Agents → Server stores an HTTPS origin (default `https://halomit.tail4e6fb2.ts.net`) in SharedPreferences. Saving a different origin immediately replaces the session, clearing drafts and pending retries. The native client sends requests through `/dashboard/chat/paired` per [[how/to/pair/the/android/hub.md]]. Use the certificate hostname because the Tailscale IP fails TLS. Tailscale Serve supplies verified login and host headers. Never forward port 4222.

For local clients, honor dashboard session and same-origin requirements. A read-only snapshot can work without chat access. Use existing ticket/login/logout flows for profiles requiring login. Keep credentials, message bodies and leaf contents out of logs and persistent client caches except for [[how/does/android/hub/cache/conversations.md]]. Dashboard authorization does not grant general administration or knowledge access. Use scoped KT tools for authorized tree browsing via a future local adapter; current dashboard HTTP lacks that interface. Keep phone transport separate from local controls.
