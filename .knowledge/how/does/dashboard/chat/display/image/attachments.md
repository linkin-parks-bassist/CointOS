---
status: green
revised_at: "2026-12-30T10:34:22+00:00"
---

The web page at `/dashboard/chat` renders referenced images in place, including in expanded inter-agent rows. In `cointos/chat.py`, history and live windows resolve local `/dashboard/chat/attachments/<32 hex digits>` references against upload metadata. The same thread visibility query supplies `reply_preview.attachments` even when the original is outside the loaded page. The stored reply event keeps its text preview.

In `cointos/chat.html`, image MIME types and common image filenames (including binary uploads) produce linked images with smaller thumbnails in reply previews. A decode failure leaves the filename as a download link. The original download route still returns an attachment. Run `python -m pytest tests/cointos/chat_browser.py -k images` with Node Playwright and Chromium to check both viewport sizes. Set `CHAT_SCREENSHOT` to an output path prefix to capture both renders.
