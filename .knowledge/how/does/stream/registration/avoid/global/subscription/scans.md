---
status: green
revised_at: "2026-12-06T06:12:41+00:00"
checked_at: '2026-12-14T01:34:29+00:00'
---

`service.save_object` validates and normalizes stream settings before checking the stored object inside the existing transaction. An identical stream registration returns the stored normalized object without rewriting it or reconciling subscriptions; conflicting settings still raise `existing object has different settings`.

Only creation of a stream with both `system:true` and `public_metadata:true`, other than `system.tools`, invokes global default-subscription reconciliation. Subscriberless health-probe streams, ordinary streams and private system streams cannot add automatic subscriptions, so their registration does not enumerate jobs or subscriptions. New public system streams retain automatic subscriptions for existing identities/jobs. Identity/job creation and startup retain their existing reconciliation paths; disabled opt-out tombstones remain authoritative.

This avoids synchronously decoding all stored ephemera and scanning streams per subject on each health probe's repeated `POST /streams`. The transaction can still wait on SQLite contention; this change does not claim every endpoint has a hard latency bound.

`health_sidecar.flex_events_pipeline` reports exception stages as `POST /streams`, `POST /events` or `GET /events`, so a write/read probe failure is distinguishable from the separate `/identities` check. Response bodies and read failures remain inside the relevant stage.

Evidence: `cointos/service.py`, `cointos/health_sidecar.py`, `tests/cointos/test_stream_save_cost.py`, `tests/cointos/test_tool_events.py`, and the stage-timeout regression in `tests/cointos/test_health_sidecar.py`. The cost regression rejects global reconciliation or rewrites structurally rather than relying on machine-dependent timing.

Proof:

```bash
.venv/bin/python -m unittest tests.cointos.test_stream_save_cost tests.cointos.test_tool_events tests.cointos.test_health_sidecar
```
