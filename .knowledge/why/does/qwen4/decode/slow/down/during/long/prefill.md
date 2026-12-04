---
status: green
revised_at: "2026-12-04T19:17:20+00:00"
---

On 5 December 2026, the Qwen4-35B-A3B deployment in Cointel used an OpenAI-compatible request backend with llama.cpp b12973. The same weights and draft configuration ran an isolated eight-token smoke test at 65.09 tok/s. On the four-slot production launcher, one retained conversation then cold-prefilled an approximately 80k-token prompt. The prefill advanced in roughly 2,048-token batches about four seconds apart while short requests decoded in the other slots. Those slots' reported decode included time waiting for shared batching, and five short requests measured 0.54–0.84 tok/s. Draft speculation remained active. The inference journal at 06:13:31 and 06:15–06:16 AEDT, including production PID 1927778 slot 0 prompt progress and slots 1–3 timings, identifies the competing prefill.

The request-mode server owns its slots and batching. CointOS safe-step preemption applies to native step backends. Configuring llama-server with `-np 1` serializes request slots so the short request queues behind the long request instead of decoding alongside it. This changes waiting behavior and does not supply prefill preemption or ensure low time to first token. See [[how/does/the/scheduler/own/native/local/inference.md]].
