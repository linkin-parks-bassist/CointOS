---
status: green
revised_at: "2026-12-23T12:55:34+00:00"
---

`cointos_scheduler/retention.py` bounds `state.sqlite3` growth via `prune_scheduler_db` (run every 60s off the event loop in `service.maintain` via `asyncio.to_thread`) and `prune_scheduler_db_all` (invoked by `cointos-scheduler prune --root ROOT --db [--vacuum]`).

In small bounded batches, it reclaims aged `events` rows (`kind='chunk'` > 1h, `kind='output'` > 24h via the `events_kind_at` index), aged completed/failed `inference` records (> 24h), `context`/`history` blobs on aged completed/cancelled `requests` (preserving `context_episodes` and `contexts` anchors), `history` seeds on imported/terminal `instances`, cached `transcripts` for deleted or aged-complete instances, and legacy `native_events` dedup rows (now deduplicated in worker memory). Completed/yielded/failed `inference` records also drop `native` state immediately on completion, and `metrics.snapshot` caches aggregations incrementally by file stat and `(count, max_rowid)`.

The partial indexes `request_context_expiry` and `inference_expiry` select the oldest eligible records by cutoff. Request selection reads anchors and expiry candidates in one snapshot. Before scrubbing, the writer rechecks current episode anchors, terminal state and age under its transaction. The query plan test checks both indexes and guards against a temporary sort.

Evidence: `cointos_scheduler/retention.py`, `store.py`, `service.py`, `worker.py`, `metrics.py`, `cli.py`, and `tests/scheduler/test_async_pruning_and_wakes.py`.
