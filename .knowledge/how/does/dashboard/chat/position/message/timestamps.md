---
status: green
revised_at: "2026-12-30T12:32:48+00:00"
---

In `cointos/chat.html`, the muted sender and timestamp form an inline block that shares the last message line’s baseline when it fits. Otherwise the block wraps below the text. The 12px left margin separates the two without a font-dependent vertical offset. The adjacent selector `article>div+small` excludes reply previews, while inter-agent summaries use their own `time` element. The controller reads the template per request, so reload the page after a CSS change. See `.local/reports/hub-chat-timestamp-polish/` for Chromium examples and baseline measurements.
