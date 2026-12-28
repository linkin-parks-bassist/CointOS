---
status: green
revised_at: "2026-12-28T00:19:56+00:00"
---

`cointos_scheduler/retention.py` bounds `state.sqlite3` growth via `prune_scheduler_db` (run every 60s off the event loop in `service.maintain` via `asyncio.to_thread`) and `prune_scheduler_db_all` (invoked by `cointos-scheduler prune --root ROOT --db [--vacuum]`).

In small bounded batches, it reclaims aged `events` rows (`kind='chunk'` > 1h, `kind='output'` > 24h via the `events_kind_at` index), aged completed/failed `inference` records (> 24h), `context`/`history` blobs on aged completed/cancelled `requests` (preserving `context_episodes` and `contexts` anchors), `history` seeds on imported/terminal `instances`, cached `transcripts` for deleted or aged-complete instances, and legacy `native_events` dedup rows (now deduplicated in worker memory). Completed/yielded/failed `inference` records also drop `native` state immediately on completion, and `metrics.snapshot` caches aggregations incrementally by file stat and `(count, max_rowid)`.

The partial indexes `request_context_expiry` and `inference_expiry` select the oldest eligible records by cutoff. Request selection reads anchors and expiry candidates in one snapshot. Before scrubbing, the writer rechecks current episode anchors, terminal state and age under its transaction. An empty request expiry index range skips the episode and context anchor scan. With candidates, the reader walks the index only until the unanchored batch fills. An empty sweep avoids the writer transaction. An unchanged stream suppression trigger survives controller restart without schema writes. A different trigger definition is replaced.

The half-hour workspace sweep skips lock checks on already-clean directories. Missing or unreadable scratch during size accounting is reported as skipped so the sweep can continue with other subtrees. Only disposable tmp and cache subtrees of eligible terminal instances are reclaimed.

The query plan test checks both indexes and guards against a temporary sort.

Evidence: `cointos_scheduler/retention.py`, `store.py`, `service.py`, `worker.py`, `metrics.py`, `cli.py`, and `tests/scheduler/test_async_pruning_and_wakes.py`.
