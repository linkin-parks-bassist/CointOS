---
status: green
revised_at: "2026-12-28T00:19:31+00:00"
---

Keep CointOS and its scheduler as light as possible at all times. The maintainer is accountable for unnecessary CPU work, wakeups, network traffic, SQL reads, SSD writes and accumulating disk clutter during idle periods, normal operation, recovery and upgrades. Treat preventable overhead as a defect and correct it at its source.

Every recurring operation needs a functional reason. Prefer notifications, bounded indexed queries and connection reuse. Avoid duplicate calls, scans, repeated serialization and unchanged writes. Cached SQL reads still cost CPU. Large model reads required by local inference are expected and must be measured separately. Eliminate avoidable writes while preserving durable acknowledgement, delivery, recovery, user holds, privacy and required diagnostics. Never trade correctness for a lower counter.

Give disposable data an owner, a retention limit and a cleanup path through existing lifecycle hooks. Remove scratch when safe and protect active sessions, retained records, user files, model caches and inference assets. Avoid adding monitors or logging that create their own load.

Verify changes under comparable idle and active workloads. Check CPU, wakeups, connection turnover, logical reads, physical I/O and retained disk use as relevant. Distinguish host counters from service attribution. Test restart and recovery before reporting the deployed result.
