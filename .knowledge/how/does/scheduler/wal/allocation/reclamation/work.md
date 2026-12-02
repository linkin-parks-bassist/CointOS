---
status: green
revised_at: "2026-12-02T13:28:40+00:00"
---

`cointos_scheduler.store.connect` sets WAL mode, synchronous FULL and a connection-local 64 MiB `journal_size_limit` on every connection. SQLite can then shrink oversized retained WAL allocation when it resets the WAL. This preserves transaction durability and does not interrupt readers.

The setting is not a hard growth ceiling: a reader holding an older snapshot can prevent reset and allow the WAL to exceed the budget. It cannot solve a full root filesystem caused by other artifacts, reclaim database contents or bound accumulated records. Never unlink a live WAL or force a busy checkpoint. Existing connections retain their previous setting until reopened; do not restart inference merely to adopt the setting.

`tests/scheduler/test_store_wal.py` verifies per-connection settings, retained reader snapshots above the budget, subsequent allocation reclamation and record persistence after reopening. Run with `PYTHONDONTWRITEBYTECODE=1 TMPDIR=/dev/shm python3 -m unittest discover -s tests/scheduler -p 'test_store*.py' -v` when disk space is constrained. Four focused tests passed on 3 December 2026. Host capacity incidents remain the health sidecar's responsibility.
