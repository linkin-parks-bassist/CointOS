---
status: green
revised_at: "2026-12-30T10:37:01+00:00"
---

For a managed agent or worker, use `send_message(to="mailbox:dashboard-chat", id="plot-1", text="Results", attachments=[{"path":"/granted/plot.png"}])`. Omit text for a file-only message. Use a new ID when editing files or their order because a retry returns the first accepted snapshot even after source changes. This route does not send to Telegram. For incoming Hub files, use `read_attachment(event_id=..., id=..., destination=...)` with a new writable path.

The controller streams originals into private chat-attachments and binds immutable metadata in the existing events transaction. POST /dashboard/chat/attachments?name=...&to=...&id=... stages a Hub upload. Send attachments:[{id}] to /dashboard/chat/messages to bind it, or use an older Android client's standalone upload URL line. Download requires a retained visible message. The server indexes pre-existing sidecar references on startup. Retention releases expired bindings and reclaims unbound uploads after one day. Per-file and message limits default to 256 and 512 MiB with 256 MiB of disk reserve (chat_file_bytes, chat_message_bytes, chat_reserve_bytes).

Android loads supported JPEG, PNG and WebP originals over its paired connection. It checks the message digest before reusing a cached copy and samples the bitmap off the UI thread. Tap an inline image to enlarge it. The file action remains available even when decoding fails.
