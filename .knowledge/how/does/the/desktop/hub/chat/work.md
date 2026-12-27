---
status: green
revised_at: "2026-12-27T11:07:09+00:00"
---

Use [[what/is/the/plan/for/a/native/chat/app/to/replace/telegram.md]] as the shared messaging contract. Android presentation follows [[what/is/the/cointos/desktop/hub/design.md]].

1. Select an agent or nested job from /dashboard/chat/agents. Keep its stable origin in the header, with a human title and full parent breadcrumb. Show holds before sending. Give archived jobs a clear explanation of possible successor creation. Follow server replacement links rather than treating a new execution as a new conversation.
2. Show the latest 100 addressed events from /dashboard/chat/messages?to=ID. Label publisher → recipient and time on each group. Keep other agents' exchanges distinguishable from David's messages. The current projection can map a bound Telegram update to the dashboard mailbox; accurate channel badges need explicit source metadata. Link to event detail where authorized. Keep native transcripts behind Console.
3. Pin a composer below the timeline. Enter sends and Shift+Enter inserts a newline in the full design. Keep in-memory drafts by address. Post {id,to,text} to /dashboard/chat/messages with the matching HTTPS Origin on Tailscale or loopback Origin locally. The durable publisher is mailbox:dashboard-chat. Keep the operation ID on uncertain retry and create another for changed content. Show accepted event ID separately from admission, transport confirmation and a reply. Sending does not release holds.
4. The live design uses /dashboard/chat/stream?to=ID. Replace the visible window on reset, merge later events by ID and sequence, and stop on removed. Ignore late frames after selection changes. Show a new-message count instead of stealing scroll while David reads older entries. Expose gaps when history exceeds the window until the shared service supports paging.
5. For “Ask about this leaf”, preview the exact selected text, revision and recipient before insertion. Respect disclosure and provider policy. Never send a whole root implicitly.

On Android, use the Send button and a multiline IME. Manual refresh reads the current window until foreground SSE ships. Agents → Server stores an HTTPS origin (default `https://halomit.tail4e6fb2.ts.net`) in SharedPreferences. Saving a different origin immediately replaces the session, clearing drafts and pending retries. The client appends `/dashboard/chat/` for chat, schedules and metrics. Use the certificate hostname because the Tailscale IP fails TLS. Tailscale Serve supplies verified login and host headers. Never forward port 4222.

For local clients, honor dashboard session and same-origin requirements. A read-only snapshot can work without chat access. Use existing ticket/login/logout flows for profiles requiring login. Keep credentials, message bodies and leaf contents out of logs and persistent client caches. Dashboard authorization does not grant general administration or knowledge access. Use scoped KT tools for authorized tree browsing via a future local adapter; current dashboard HTTP lacks that interface. Keep phone transport separate from local controls.
