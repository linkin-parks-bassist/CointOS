---
status: green
revised_at: "2026-12-30T19:49:19+00:00"
checked_at: "2026-12-14T01:34:31+00:00"
---

The dashboard uses live measurements for decode and prefill. The metrics endpoints retain continuous-time EMA estimates.

**Measurement.** `cointos_scheduler/throughput.py` (`Meter`) keeps per-instance decode and prefill accumulators keyed by job owner plus a single-owner active GPU phase (`set_phase`: `'prefill'`, `'decode'`, or `None`). The step loop in `cointos_scheduler/service.py` binds the running job's owner around `model.step` and clears the phase at request exit. Native prefill and think calls clear it in their own finally blocks before verification, checkpointing or another dispatch. Native transports (`control_socket.call`, `native_http._request`) call `throughput.observe` per streamed decode frame; for JSON `think` receipts, `native_http.call` observes `len(tokens)` once and fills wall-clock `generation_seconds` when absent. `control_socket.step` calls `throughput.phase('prefill'|'decode')` and `throughput.observe_prefill(pf_new, seconds=prefill_seconds, position=end, total=len(tokens))` so the first prefill receipt reports exact `tokens / seconds`. The stream carries `prefill_reading` from live layer measurements or timed suffixes and `decode_reading` from token counts over intervals of at least 100 ms. The Qwen4 native profile ([[how/to/configure/scheduler/backend/tuning/profiles.md]]) leaves `prefill_progress_tokens` unset. One prefill call covers up to 2,048 initial or 1,024 subsequent tokens, shortened at prefix boundaries. Keep this intact. Each extra call forces final logits and may trigger checkpoint capture.

When Qwen4 advertises `prefill_stream`, the HTTP adapter requests streaming. HIP host callbacks mark every four completed layers of batches of at least 32 tokens. The bridge reports cumulative token equivalents (rows × fraction of 40 layers completed) and elapsed nanoseconds. The Python backend differences these over at least 80 ms. The meter publishes the latest rate and timestamp for the active owner. Only the terminal receipt credits tokens and advances prompt position. The scheduler validates position and exact token identity. A 2,048-token live probe delivered 29 rate samples in 2.66 seconds. For image history, the Halogen frontend watchdog requests backend progress events. It passes progress-only SSE lines to the request observer before filtering them from client responses and chunk receipts. Positive `processed − cache` deltas use increasing `time_ms` for rates even on bursts shorter than 100 ms. The paired chart shows zero prefill during decode. Each decode frame decays the accumulator by `exp(-Δt/τ)` and adds its tokens (rate `accumulator/τ`; default `τ = 3 s`, overridden by `throughput_tau_seconds`). Time-sliced instances therefore sum to the GPU's real throughput. Hosted requests are not counted. Local request-mode forwarding parses `logprobs.content`, per-chunk `timings.predicted_n`, or (when neither is present) plain OpenAI streaming delta chunks in `metrics.py`, plus `prompt_progress` when `return_progress:true` is enabled.

llama.cpp refuses `logprobs` when tools and streaming combine (`logprobs is not supported with tools + stream`). `model.forward` retries once without `body_defaults` logprobs, caches the rejection per target/model, and leaves client-set logprobs untouched (`080870ee`).

**Halogen Flash Next 0.23.4.** `engine.py` mounts the CointOS bridge `halogen_control.py` as `/halogen/tools/control.py`. It advertises `prefill_stream` and emits `prefill_reading` from positive deltas of `processed − cache` and `time_ms` on frontend `P` events. Only the receipt credits tokens. A live 2,048-token probe yielded five readings in 1.336 seconds. Dashboard gaps reached 420 ms. Native cadence limits the 5 Hz target.

**Delivery.** Authenticated `GET /telemetry/stream` pushes one frame on connect, then immediately on phase changes and every 100 ms during rate updates, with 15 s comment keepalives while idle. Frames carry `tau_seconds`, `now`, explicit `decoding`/`prefilling` booleans, and per-instance accumulators. `/telemetry` exposes `throughput` rates (including `decode_tps` and `prefill_tps`).

**Dashboard.** CointOS relays the stream at loopback `GET /dashboard/stream` with self-describing `decoding`, `prefilling`, `decode_tps`, `prefill_tps`, per-instance `tps`, and `tokens_over_tau_window`, and exposes numeric-only snapshots at no-auth loopback `GET /metrics` and `GET /dashboard/metrics`. Browser smoothing is owned by `how/does/the/dashboard/smooth/live/decode/throughput/in/the/page.md`.

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings tests/scheduler/test_halogen_prompt_guard.py tests/scheduler/test_throughput.py tests/scheduler/test_request_telemetry.py tests/scheduler/test_local_request_stall.py tests/scheduler/test_inference_recovery.py::InferenceRecoveryTest::test_logprobs_body_default_stripped_and_cached_on_tools_stream_400 tests/cointos/test_dashboard_stream.py tests/cointos/test_dashboard_telemetry.py
```

Tests cover steady rate, time-slicing, decay, explicit phase flags, exact first-chunk prefill rate, thread attribution, plain-delta/reasoning counting, SSE phase wakeups, relay retry, image-history progress filtering and paired chart projection.
