---
status: green
revised_at: "2026-12-30T10:39:49+00:00"
---

The web page at `/dashboard/chat` renders structured files in the message body, including in expanded inter-agent rows. History and live windows project trusted metadata from the message's attachment bindings. An indexed legacy URL renders in place, but a new reference to another message's file confers no access. The same thread visibility query supplies `reply_preview.attachments` even when the original is outside the loaded page. The stored reply event keeps its text preview. See [[how/to/send/files/to/hub/chat.md]] for publishing and staging.

In `cointos/chat.html`, JPEG, PNG and WebP metadata selects linked images with smaller thumbnails in reply previews. Other files and failed decodes show download links. Run `python -m pytest tests/cointos/chat_browser.py -k images` with Node Playwright and Chromium to check both viewport sizes. Set `CHAT_SCREENSHOT` to an output path prefix to capture both renders.
