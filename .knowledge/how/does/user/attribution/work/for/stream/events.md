---
status: green
revised_at: "2026-12-18T14:20:25+00:00"
---

On authenticated admin `POST /events`, the optional top-level `user` (validated by `named`) sets the publisher to `user:<name>`. Omission defaults to `system`. Agent `emit_event` uses the calling actor. `context.py` renders ordinary text payloads using `text` alone with the publisher in the header, so `payload.author` cannot establish sender attribution. See `service.py` (`handle`, `tool`) and [[how/do/agents/create/event/streams.md]].
