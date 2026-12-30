---
status: green
revised_at: "2026-12-30T12:01:09+00:00"
---

In `cointos/chat.html`, the dashboard web chat floats the muted sender and timestamp to the right of the last message line when they fit. Otherwise they wrap below the text. The adjacent selector `article>div+small` excludes reply previews, while inter-agent summaries use their own `time` element. The controller reads the template per request, so reload the page after a CSS change. See `.local/reports/chat-timestamp-position/` for Chromium examples.
