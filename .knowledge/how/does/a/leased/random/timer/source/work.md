---
status: green
revised_at: "2026-12-18T14:29:31+00:00"
---

An admin-configured plugin source with module `cointos.leased_timer` takes a lease file path (`lease`), freshness limit (`ttl` seconds), positive `minimum` and `maximum` delays in seconds, and a `message`. Set `poll_seconds` below the TTL. Each source owns its cursor. While the file mtime is fresh, `poll` draws an independent uniform interval on activation and after each `timer.due` publication. A late poll emits once. Missing or expired leases clear the cursor. `service.poll_source` commits the event and the updated cursor together.
