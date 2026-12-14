---
status: green
revised_at: "2026-12-14T08:43:57+00:00"
---

For the non-VMM Qwen4 native bridge, 30 recurrent layers with (3 × 8192 + 4096 × 128) float32 values each plus 8192 × 9 float32 PLE history values total 66,158,592 bytes (63.09 MiB) per recurrent checkpoint before draft state and logits. A resident rewind relies on the owner's existing attention prefix.

A full save serializes the rewind ring (up to eight points plus distribution and draft data) into metadata and writes current recurrent state and populated attention caches separately. Ten attention layers plus the draft cache use 11 × 2560 bytes per position. At 18,219 tokens that is about 489 MiB for attention alone. A full ring and current state can bring the total above 1 GiB. These are layout estimates. The engine receipt reports actual bytes. VMM uses a different representation.

Evidence in qwen4-moe-dispatch/native/context_plan.h, engine.cpp dump_resident_file and serve_bridge.cpp handle_save and write_meta_file. See [[how/does/the/scheduler/restore/portable/inference/snapshots.md]].
