---
status: green
revised_at: "2026-11-25T23:04:34+11:00"
---

`halogen_control.py` forwards accepted native `T` tokens from `engine.generate` during a bounded generation step. `think` with `stream: true` returns newline-delimited JSON (`application/x-ndjson`): each `stream` frame contains token IDs and base64-encoded raw `token_bytes`; the terminal `result` contains the authoritative completed vector and timing/cache metadata. Speculative proposals are not displayed: these are the accepted tokens exposed by the native frontend.

`backend_halogen._call_stream` validates IDs, byte encoding and requested token bounds before calling `on_tokens(ids, bytes)`. It rejects truncation or disagreement with the terminal vector and never publishes that vector twice. Older JSON-only frontends remain compatible through whole-step fallback. `lanes.arrived` decodes UTF-8 across token/step boundaries and forwards deltas through normal gateway SSE without per-token detokenize requests or disk polling.

Source terminal results also forward native speculation counters through the pinned frontend's canonical `api.timings_of(done, engine.info)`: `draft_rounds` uses native `rounds`, `draft_tokens` uses `draft_n`, and `draft_accepted_tokens` uses `draft_n_accepted`. Native `commit` is not an acceptance count: the canonical helper accounts for target rounds, shared tokens, prompt lookup and grammar contributions. Publish this complete counter set only when native rounds and both computed counts are available; older helpers/events omit it rather than inventing zeros. This source-only counter addition requires frontend container recreation before live use; it was not deployed during hardware measurements. Native step timing remains `done.decode_ms / 1000`, separate from wall time and cumulative agent counters.

The producer queues accepted tokens independently of HTTP consumption and holds the native gate/slot through its terminal event. Reader disconnection/cancellation drains the bounded step, preserving ownership before another operation. This changes neither scheduling/preemption boundaries nor retained-cache, sampling or adaptive MTP policy. Daemon replacement cannot reload the running frontend; installation requires recreating its container.

`tests.test_backend_halogen` passes 16 generated checks, including actual control-route fixtures for early delivery, Unicode pieces, malformed/truncated streams, vector mismatch, JSON fallback, disconnect/cancellation ownership, canonical counter delegation and missing-counter compatibility. Related coverage belongs to `tests.test_backend_gufo`, `tests.test_settings` and `tests.test_gateway_disconnect`.

Retained native streaming evidence under `~/.local/state/cointos/halogen-streaming/` and `stream-cadence/` covers early HTTP delivery, unchanged token output, split Unicode, typed-tool/result continuation and visible OpenCode TUI updates. Those bounded checks establish transport behavior; they do not qualify current long-context decode throughput, scheduler contention or whole-request latency. The integration owner `how/to/integrate/halogen/with/cointos.md` owns backend qualification and settings.
