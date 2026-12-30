---
status: green
revised_at: "2026-12-30T11:47:14+00:00"
---

For a managed agent or worker, use `send_message(to="mailbox:dashboard-chat", id="plot-1", text="Results", attachments=[{"path":"/granted/plot.png"}])`. Omit text for a file-only message. Use a new ID when editing files or their order because a retry returns the first accepted snapshot even after source changes. This route does not send to Telegram. For incoming Hub files, use `read_attachment(event_id=..., id=..., destination=...)` with a new writable path.

The controller streams originals into private chat-attachments and binds immutable metadata in the existing events transaction. POST /dashboard/chat/attachments?name=...&to=...&id=... stages a Hub upload. Send attachments:[{id}] to /dashboard/chat/messages to bind it, or use an older Android client's standalone upload URL line. Download requires a retained visible message. The server indexes pre-existing sidecar references on startup. Retention releases expired bindings and reclaims unbound uploads after one day. Per-file and message limits default to 256 and 512 MiB with 256 MiB of disk reserve (chat_file_bytes, chat_message_bytes, chat_reserve_bytes).

Android Hub fetches originals over the paired connection and verifies cached copies against the message digest when present. It samples supported raster images off the UI thread. JPEG, PNG, WebP, GIF, BMP, HEIC and AVIF previews depend on platform decoding; animated images show a still. Images and videos appear above the caption at conversation width up to 420 dp. Other files retain their paperclip rows.

Tap media to enlarge it or press Play for inline video with Android playback controls. Hold the media or tap its three dots to choose Save to device, which writes the original through Android’s document picker. If previewing fails, retry from the tile or save from its menu.
