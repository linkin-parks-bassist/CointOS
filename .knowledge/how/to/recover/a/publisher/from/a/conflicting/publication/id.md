---
status: green
revised_at: "2026-12-07T05:02:43+00:00"
---

A publication operation ID is controller-wide. An identical request replays the original event without delivering it twice. The canonical JSON fingerprint covers stream, type, payload, authenticated publisher and causation, not acceptance time. Payload tombstoning leaves the operation and fingerprint intact. Never delete or reset the accepted receipt to publish a correction.

Freeze the intent before first sending. Reuse it after transient failures or unknown acknowledgement. To publish a genuine edit, use a stable new operation ID per logical revision (for example producer:item:revision), preserving correlation to the original item. A fresh random ID per poll defeats deduplication. Avoid mutable poll timestamps in retried payloads.

A conflicting request returns HTTP 400 with error `publication ID reused with different content`, `code: publication_id_conflict`, and `retryable: false`. Older controllers return the same status and message without the fields. No conflicting event or delivery is created. The publisher should durably quarantine that item before moving its cursor and continue unrelated items. A client with batch-atomic cursors needs durable per-item accounting before advancing.

Admin `GET /publication_conflicts` lists outstanding conflict counts since the last accepted publication (including identical replay) for each publisher/stream using the ordinary publish path, plus last-conflict time. No payload or operation ID is stored in the health record. This counts requests, not poll cycles; unrelated success on the same pair clears the count. Registered polling sources separately report `source_status`. Only the external producer can distinguish a healthy empty poll from a stalled process without a heartbeat or expected schedule. A producer-side alert should count consecutive failed cycles and track last successful poll independently of event volume.

Evidence: `cointos/service.py`, `storage.py`, `retention.py`, and `test_agent_tool_publish_existing_stream_and_authenticated_sender`.
