---
status: green
revised_at: "2027-01-02T16:48:17+00:00"
checked_at: "2026-12-14T01:34:28+00:00"
---

Lifecycle/control, worker-death recovery, backend-refresh recovery and injection filter request ownership and relevant states in SQLite before decoding JSON, using `store.instance_requests`. Wait registration uses `store.request_metadata`. Transport gates check request IDs and admission timestamps. Both exclude retained text, context and history. Wait registration re-reads each queued request inside its transaction before updating it, preserving its full payload. The explicit requests endpoint still returns full per-instance history, without decoding unrelated instances.

Do not use global `store.all_records(db, 'requests')` for per-instance operations. Memory scales with selected live requests or compact per-instance metadata, rather than the complete retained prompt ledger. This is not a fixed-byte cap: a selected request or an explicitly requested history may still be large.

`tests/scheduler/test_request_read_bounds.py` protects owner/state filtering, stop/resume/complete semantics, queued wait payload preservation, injection selection and metadata-only wait gates. Its synthetic ledger exceeds 8 MiB while control-operation Python allocations stay below 2 MiB.

On scheduler initialization, the partial `requests_live` index covers queued/running inputs across instances for the health sidecar and restart injection recovery. `metrics_cursor` preserves rowid order within metrics; `metrics_completed_at` restricts recent progress checks to valid completed metrics in the timestamp range. These indexes cost space and maintenance on matching writes. The sidecar remains read-only and its existing SQL works before migration. `tests/cointos/test_health_sidecar.py` checks plans after upgrading populated tables with a malformed legacy metric.

On halomit, read-only EXPLAIN QUERY PLAN against the initialized scheduler store (SQLite 3.45.1) confirms requests_live for the cross-instance probe, metrics_completed_at for both time bounds, and metrics_cursor for MAX(rowid) and forward and reverse rowid seeks. Grouping recent completions still requires a temporary B-tree. A five-minute completion query, live request query, cursor initialization and empty tail read together took 868 SQLite VM instructions with zero process read_bytes or write_bytes deltas. This cached sample does not measure cold reads or writer overhead.

The upgraded-store health test counts VM instructions across hanging-request and metric cursor probes. Increasing old rows from 1,000 to 5,000 per kind must keep work below twice baseline with identical results.

Open-inference controls repeat the literal open-state predicate alongside their narrower bound states so SQLite can use `inference_open_by_instance`. Episode admission and retired-session cleanup compute maximum event times with `events_owner_kind_seq` to avoid visiting unrelated owners. A resumed admitted episode uses its durable anchor without fetching completion times or legacy receipts.

The allocator can retain released prompt allocations. An isolated read of the 185 MiB production request ledger peaked at about 371 MiB RSS and retained about 344 MiB after release and collection. This demonstrates avoidable amplification, but does not prove the sole cause of an observed controller high-water mark. Numeric telemetry performance caches do not retain prompt text.

Proof:

```bash
.venv/bin/python -m pytest -q tests/scheduler/test_request_read_bounds.py tests/cointos/test_health_sidecar.py::HealthSidecarTests::test_hanging_requests_recognizes_completed_metrics_without_diagnostics
```
