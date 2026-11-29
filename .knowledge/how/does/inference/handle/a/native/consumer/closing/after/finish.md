---
status: green
revised_at: "2026-11-26T00:32:47+11:00"
---

A native consumer can close its HTTP stream immediately after successfully receiving a finish_reason frame, before the upstream's trailing blank line or [DONE]. service.inference records delivered_terminal only after that terminal frame was written successfully. A later ConnectionError then commits the inference as complete, preserves compaction acceptance when applicable and records complete numeric telemetry, without publishing an inference failure or scheduling a duplicate attempt.

A connection failure before successful terminal delivery remains uncertain and follows existing visible recovery. This distinction does not infer completion from partial text/tool arguments or suppress genuine upstream errors. Native OpenCode remains authority for the actual transcript/tool outcome.

Evidence: service.py emit/exception handling and tests/test_inference_recovery.py test_native_close_after_finish_is_complete_not_a_retry. The generated HTTP fixture forces a downstream close after finish and verifies complete receipts/metrics with no last_error. Live pre-repair numeric receipts showed repeated Cannot write to closing transport despite native turns completing, so those uncertain metric states are not proof that the underlying jobs failed.
