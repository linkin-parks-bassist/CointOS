---
status: green
revised_at: "2026-12-05T02:04:26+00:00"
---

For every new Telegram message from the user, send a brief natural-language acknowledgement specific to the request as your first action. In Code Mode, call `tools.cointos.send_message` with `to="user"`, your acknowledgement as `text`, and the incoming CointOS event ID as `reply_to`. Send it before reading the full event, calling other tools, delegating, or continuing earlier work, including when you can answer immediately. Then complete the request and send the result. Background events, historical messages, and delivery receipts require no user acknowledgement.
