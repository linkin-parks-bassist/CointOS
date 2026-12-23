---
status: green
revised_at: "2026-12-23T12:50:52+00:00"
checked_at: "2026-12-14T01:34:28+00:00"
---

Lifecycle/control, worker-death recovery, backend-refresh recovery and injection filter request ownership and relevant states in SQLite before decoding JSON, using `store.instance_requests`. Wait registration uses `store.request_metadata`. Transport gates check request IDs and admission timestamps. Both exclude retained text, context and history. Wait registration re-reads each queued request inside its transaction before updating it, preserving its full payload. The explicit requests endpoint still returns full per-instance history, without decoding unrelated instances.

Do not use global `store.all_records(db, 'requests')` for per-instance operations. Memory scales with selected live requests or compact per-instance metadata, rather than the complete retained prompt ledger. This is not a fixed-byte cap: a selected request or an explicitly requested history may still be large.

`tests/scheduler/test_request_read_bounds.py` protects owner/state filtering, stop/resume/complete semantics, queued wait payload preservation, injection selection and metadata-only wait gates. Its synthetic ledger exceeds 8 MiB while control-operation Python allocations stay below 2 MiB.

The allocator can retain released prompt allocations. An isolated read of the 185 MiB production request ledger peaked at about 371 MiB RSS and retained about 344 MiB after release and collection. This demonstrates avoidable amplification, but does not prove the sole cause of an observed controller high-water mark. Numeric telemetry performance caches do not retain prompt text.

Proof:

```bash
.venv/bin/python -m pytest -q tests/scheduler/test_request_read_bounds.py
```
