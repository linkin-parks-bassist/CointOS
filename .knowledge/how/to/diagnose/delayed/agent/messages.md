---
status: green
revised_at: "2026-12-14T07:34:47+00:00"
---

Compare event publication time with scheduler `request.accepted` mode and timestamp and the request’s `admitted_at`. A queued message can wait behind an active turn even after rapid acceptance. An explicit `inbox()` read can reveal it earlier. Check subscription `delivery_mode`, live `agent.json` stream override, stream `delivery_mode`, then live `event_delivery` in that order. The registration definition can differ from the live file. `cointos/context.py` owns resolution and `cointos/service.py` applies it. The maintainer confirmed that changing `queue` to `inject` delivered a test message mid-turn. Scheduler admission occurred 1.11 seconds after publication.
