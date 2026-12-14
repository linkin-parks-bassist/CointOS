---
status: green
revised_at: "2026-12-06T23:38:31+00:00"
checked_at: '2026-12-14T01:34:28+00:00'
---

HTTP `POST /instances/ID/inputs` awaits `submit_input_async`. Its `_persist_input` validation and durable admission transaction run through `asyncio.to_thread`, so a worker holding SQLite's writer does not freeze the controller event loop. The existing per-instance `control_locks` lock serializes this admission path with controls; SQLite remains the sole authority for accepted requests and replay.

`_finish_input` runs after commit on the controller loop, where it updates input notices and calls `ensure_worker` for watch registration/spawning. Replayed IDs return their existing durable receipt without duplicate accepted events or worker startup. The synchronous Python `submit_input`/`submit` API uses these same persistence/finalization functions. Stopped/exhausted/terminal rejection and expected-backend/provider validation remain in authoritative admission.

This isolates admission's writer wait, not every controller operation: finalization and other synchronous commands can still touch SQLite. A successful HTTP receipt never precedes its commit. Cancellation or a lost HTTP acknowledgement does not undo an already committed admission; retry the same ID for its receipt.

`tests/scheduler/test_submit_input_contention.py` holds a real writer while checking loop progress and absence of premature receipt/notification, then releases it and verifies durable acceptance and idempotent replay. It also checks HTTP async routing and stopped-instance rejection. Replacing the async implementation with the former synchronous call makes the writer-held regression fail.

Proof:

```bash
.venv/bin/python -m unittest tests.scheduler.test_submit_input_contention tests.scheduler.test_wait_admission tests.scheduler.test_injection_read_contention tests.scheduler.test_request_read_bounds tests.scheduler.test_first_response_fallback tests.scheduler.test_activity
```
