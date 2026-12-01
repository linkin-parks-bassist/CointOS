---
status: green
revised_at: "2026-11-26T17:11:54+11:00"
---

Compaction uses the same episode boundary as ordinary generation. It must summarize the selected startup/event history and current working trace, not resurrect earlier native episodes retained on disk. context.for_compaction preserves the summarizer's system role and presents inherited instructions/history as data. Separate chat messages are projected at the exact anchor; a rendered transcript contained in one user string is trimmed at that anchor while retaining its complete working tail and tool-result text. Ephemera with preserve_native_history retain the full job instead.

After a compaction receipt, context.after_compaction still applies an existing episode anchor rather than blindly restoring archived native turns. If the native summary replaced that anchor, it retains the summary and later trace without re-injecting old history. Canonical transcript files remain intact.

Compaction uses the stable instance:client:compaction scheduling/cache identity, separate from ordinary generation, so concurrent summarization cannot overwrite the ordinary client's owner state. The instance remains the lifecycle authority and telemetry owner. Telemetry labels purpose and exposes only message roles, types, lengths and anchor-presence flags, never their text.

Evidence: context.py, service.py and inference_control.py; test_context.py, test_context_continuation.py and test_prefill_disconnect.py qualify both message representations, current tool effects, summaries and separate owner IDs without GPU inference. In the assisted local folder-watch qualification, the compaction prompt fell from 167,218 to 44,908 tokens; a subsequent generation used 19,396 prompt tokens with 34 new prefill tokens. Those are bounded observations, not a general throughput guarantee.
