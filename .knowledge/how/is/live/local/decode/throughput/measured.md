---
status: green
revised_at: "2026-12-11T00:02:10+00:00"
---

Live decode throughput is generated tokens per wall-clock second, smoothed as a continuous-time exponential moving average. It covers measured local inference, and one figure describes the whole GPU.

**Measurement.** `cointos_scheduler/throughput.py` keeps one accumulator per scheduler instance, keyed by job owner, the same key `/telemetry` instances use. The step loop in `cointos_scheduler/service.py` binds the running job's owner around `model.step`. Both native transports (`control_socket.call`, `native_http._request`) call `throughput.observe` per streamed frame; for JSON `think` receipts, `native_http.call` observes `len(tokens)` once (excluding `prefill`/NDJSON double-counts) and fills wall-clock `generation_seconds` when absent. Each frame decays the accumulator by exp(-Δt/τ) and adds its tokens, and the rate is accumulator/τ, so a steady r tok/s settles at r. τ is 3 s; the scheduler config key `throughput_tau_seconds` overrides it. Instances that share the GPU in time slices therefore sum to the GPU's real throughput. Summing each active agent's in-slice `active_decode_tps` instead reads about twice the real rate for two time-sliced agents. Hosted requests are not counted. Local request-mode forwarding also records the number of entries in each streamed choice's `logprobs.content` array. `metrics.py` parses numeric progress from SSE, and `service.py` feeds only newly observed token counts into the same meter. Text chunks are never treated as tokens; terminal usage totals do not produce a delayed rate spike. Configure an endpoint supporting this protocol with `body_defaults.logprobs:true` and `top_logprobs:0`. Gufo additionally supports `return_progress:true` for `prompt_progress` prefill counters.

llama.cpp refuses `logprobs` when tools and streaming combine (`logprobs is not supported with tools + stream`). `model.forward` therefore retries such a request once without the `body_defaults` logprobs, caches the rejection per target and model, and leaves explicitly client-set logprobs untouched (commit `080870ee`). Tool-using local turns on that backend then have no per-token rate; usage totals and prompt progress remain. Request lifecycle observations cover both scheduler pools and direct `upstream_scheduler` forwarding and are removed in the handler's `finally` block.

**Delivery.** Nothing polls for it. Authenticated `GET /telemetry/stream` on the scheduler is a server-sent event stream. It sends one frame on connect, then one whenever tokens arrive, coalesced to at most one per 100 ms, and comment keepalives every 15 s while idle. Each frame carries `tau_seconds`, the scheduler's `now`, and each instance's accumulated `tokens` and `at`. Readers decay that state to their own clock, so idle periods need no messages. `/telemetry` also reports the instantaneous `throughput` rates. `cointos/telemetry.py` projects them as `throughput` and `local_generation`, which is the total plus the count of instances above 0.05 tok/s.

**Dashboard.** CointOS relays the stream at loopback `GET /dashboard/stream` (`dashboard.stream`) and passes on only numbers keyed by instance ID. If the scheduler stream is down, the relay keeps the browser connection open, sends an `offline` event, and retries upstream with backoff from 0.5 s, doubling to 30 s. The page smooths the frames with its own faster time constant (how/does/the/dashboard/smooth/live/decode/throughput/in/the/page.md).

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings tests/scheduler/test_throughput.py tests/scheduler/test_request_telemetry.py tests/scheduler/test_inference_recovery.py::InferenceRecoveryTest::test_logprobs_body_default_stripped_and_cached_on_tools_stream_400 tests/cointos/test_dashboard_stream.py tests/cointos/test_dashboard_telemetry.py
```

Tests cover steady rate, time-slicing, decay, thread attribution, logprobs/JSON-think timing (`test_native_http.py`), SSE push, relay retry and projection.
