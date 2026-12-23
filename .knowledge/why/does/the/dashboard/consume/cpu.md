---
status: green
revised_at: "2026-12-23T12:50:52+00:00"
---

A visible dashboard requests a fresh snapshot on activity and committed state changes. Runtime activity can reuse the event tail, roster and delivery metadata while the upper database and WAL stay unchanged. A fresh snapshot batches live execution summaries and fetches metrics and telemetry. Snapshot reads must never generate their own state notifications.

Linux IN_CLOSE_WRITE can mean a writable descriptor closed without a commit. The upper CommitWatcher checks PRAGMA data_version on one persistent read-only connection before notifying subscribers. A busy observer conservatively wakes subscribers. Both stores use mode=ro for ordinary read paths and suppress unchanged record updates. No periodic dashboard refresh is needed.

Verify with tests/cointos/test_dashboard_stream.py and a client following the browser’s 60 ms debounce. Count fresh requests over a quiet interval and verify genuine changes still arrive. Compare CPU-seconds per second with the stream alone and with the refresh handler enabled.
