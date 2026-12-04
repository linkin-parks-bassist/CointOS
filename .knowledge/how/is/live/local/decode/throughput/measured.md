---
status: green
revised_at: "2026-12-04T06:33:44+00:00"
---

Live decode throughput is generated tokens per wall-clock second, smoothed as a continuous-time exponential moving average. It covers local native inference only, and one figure describes the whole GPU.

**Measurement.** `cointos_scheduler/throughput.py` keeps one accumulator per scheduler instance, keyed by job owner, the same key `/telemetry` instances use. The step loop in `cointos_scheduler/service.py` binds the running job's owner around `model.step`. Both native transports, `control_socket.call` and `native_http._request`, call `throughput.observe` with each streamed token frame's token count. Each frame decays the accumulator by exp(-Δt/τ) and adds its tokens, and the rate is accumulator/τ, so a steady r tok/s settles at r. τ is 3 s; the scheduler config key `throughput_tau_seconds` overrides it. Instances that share the GPU in time slices therefore sum to the GPU's real throughput. Summing each active agent's in-slice `active_decode_tps` instead reads about twice the real rate for two time-sliced agents. Hosted requests are not counted, and no native operation outside the step loop streams tokens.

**Delivery.** Nothing polls for it. Authenticated `GET /telemetry/stream` on the scheduler is a server-sent event stream. It sends one frame on connect, then one whenever tokens arrive, coalesced to at most one per 100 ms, and comment keepalives every 15 s while idle. Each frame carries `tau_seconds`, the scheduler's `now`, and each instance's accumulated `tokens` and `at`. Readers decay that state to their own clock, so idle periods need no messages. `/telemetry` also reports the instantaneous `throughput` rates. `cointos/telemetry.py` projects them as `throughput` and `local_generation`, which is the total plus the count of instances above 0.05 tok/s.

**Dashboard.** CointOS relays the stream at loopback `GET /dashboard/stream` (`dashboard.stream`) and passes on only numbers keyed by instance ID. If the scheduler stream is down, the relay keeps the browser connection open, sends an `offline` event, and retries upstream with backoff from 0.5 s, doubling to 30 s. The page maps the scheduler clock onto its own and records one knot per frame: the time and the total decayed token count. It evaluates the resulting piecewise-exponential curve for the headline, each agent's live share and a two-minute chart. Between frames the rate falls towards zero on its own. The page animates only while the rate is above zero or nonzero history remains in the chart window.

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings tests/scheduler/test_throughput.py tests/cointos/test_dashboard_stream.py tests/cointos/test_dashboard_telemetry.py
```

These tests cover a steady rate, time-sliced sharing, decay without updates, token attribution across worker threads, stream push and authentication, the relay's whitelist and offline retry, and the telemetry projection.
