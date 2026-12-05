---
status: green
revised_at: "2026-12-05T12:24:58+00:00"
---

The 5 December 2026 23:23 AEDT Gufo request for Amateur reused only 7,708 tokens of an 80,631-token prompt, leaving 72,923 tokens to prefill. Inference progressed steadily at about 754 tokens/s; that amount of recomputation requires about 97 seconds. Dashboard `/dashboard/data` attributed the matching prompt/cache/progress counts to Amateur's instance `event_58d72547a89f9b47d938f8af9580add8`. GPU utilization was 100% at 75 C. Queue time was 51 ms, so this request's delay was dominated by prompt computation.

The inference journal's request `r400` (progress request 240) ended disconnected/cancelled at 23:24:36 after 92.9 seconds, with 70,016 prefill tokens processed and zero generated tokens. Cancellation therefore added a separate failure to deliver output after nearly completing prefill. The log does not identify why its caller disconnected.

The RAM checkpoint ledger was about 15.50 billion bytes, and nearby requests repeatedly logged `frontier_capture_refused reason=headroom` with retention removals. This establishes cache pressure, but does not establish whether this particular 7,708-token selection resulted from eviction, a changed rendered prefix, or both. Nearby requests reused 82,012 and 82,276 tokens successfully, so the deployment had not lost all long-prefix reuse. A following request selected 79,296 cached tokens for an 88,758-token prompt; identity attribution for that following request has not been established.

To resolve the deeper cause, correlate locally filtered scheduler request/context fingerprint metadata with Gufo retention selections and compare exact prefix divergence without exposing prompt content. Separately identify the caller cancellation at 23:24:36. Do not infer cache correctness from TTFT or increase cache grants without measuring host headroom.

Evidence: content-free live dashboard projection and `journalctl --user -u cointos-inference` progress, cache and completion fields at 23:19–23:24 AEDT. [[how/to/diagnose/cointelamateur/stopped/responding.md]] owns the diagnostic procedure; [[how/must/event/windows/preserve/cache/reuse.md]] owns context identity/fingerprints.
