---
status: green
revised_at: "2026-12-05T12:17:38+00:00"
---

The dashboard distinguishes scheduler service health from native step controls. A successful scheduler settings response has `available:true`; `can_control` depends on a local step backend. Request-mode Gufo therefore displays `Online · request mode` and does not expose ineffective native chunk controls.

`inference_control.snapshot()` includes local request-mode configured models, explicitly labelled `Configured model` in the dashboard. Configuration does not establish resident weights or their size. Native step models retain their weight information. Host GPU utilization is sampled independently.

Local request forwarding contributes exact token counts from streamed `logprobs.content` records to the shared throughput meter. Gufo supports `body_defaults` containing `logprobs:true`, `top_logprobs:0`, `return_progress:true`, and `stream_options:{include_usage:true}`. Cointel's four Gufo local aliases enable these defaults. Its prompt-progress events establish the prefill phase and numeric prompt/cache/processed counts; output establishes decoding. A 0.0 decode rate during prefill is expected: prompt processing consumes the GPU without generating output tokens. Check advancing prefill counters before diagnosing a stall or crash. Before either observation, a forwarded request remains Running. The dashboard does not infer Prefilling from its executing count.

The earlier unavailable/zero-rate combination came from treating the presence of step-mode backends as service health and observing tokens only in native step transports. The implementation now covers local request-mode execution through both pooled and direct upstream-scheduler forwarding. Request observations are removed on completion, cancellation or failure; final usage totals never double-count streamed tokens.

Evidence: `cointos_scheduler/inference_control.py`, `metrics.py`, `service.py`, `cointos/telemetry.py`, `dashboard.py`, and `tests/scheduler/test_request_telemetry.py`. A Gufo protocol probe returned prompt progress and one token record per generated token with speculative drafts still accepted. Live deployed dashboard snapshots showed advancing generated-token counts, prefill transitions, and measured rates reaching about 59 tok/s. Dashboard HTTP routes preserve backend control capability independently of caller authorization; the page separately gates controls with the caller's top-level permission.
