---
status: green
revised_at: "2026-12-30T11:40:25+00:00"
---

The dashboard web chat renders bound images and videos above the caption, including inside expanded inter-agent rows. Both use the available bubble width up to 420 CSS pixels and preserve aspect ratio. Tap the media to open a viewport-sized viewer. Videos have native controls below the tap area. Hold the media or press ⋮ for the same Save download. Other files and failed decodes use compact file links. Reply previews use smaller image thumbnails.

History and live windows project trusted metadata from the message's attachment bindings. An indexed legacy media URL is omitted from the caption; a new reference to another message's file confers no access. The same thread visibility query supplies reply_preview.attachments even when the original is outside the loaded page. See [[how/to/send/files/to/hub/chat.md]] for publication and staging.

In cointos/chat.html the MIME type selects the decoder. For generic binary snapshots, including movies, common filename extensions select a decoder to try. The chat page policy allows same-origin media while downloads retain their original attachment headers. Run `python -m pytest tests/cointos/chat_browser.py` with Node Playwright, Chromium and ffmpeg with libvpx for the mixed-media test. CHAT_SCREENSHOT takes an output path prefix for the image and reply preview renders.
