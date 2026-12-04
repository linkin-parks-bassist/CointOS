---
status: green
revised_at: "2026-12-04T07:31:31+00:00"
---

On Halogen Flash-Next, a long local turn can deliver about 50 generated tokens/s even when its recent native chunks decode at about 60. The scheduler runs bounded native steps. Every decode step checks engine identity and residents, selects the retained token prefix, streams a bounded continuation, and detokenizes the generated output. The scheduler also processes and persists step state. These operations and any native prefill are outside the engine's decode timer. Smaller chunks repeat those operations more often. See [[how/is/live/local/decode/throughput/measured.md]] for the live wall-clock meter.

On halomit at 18:25–18:27 AEDT on 4 December 2026, three ordinary Halogen 0.20.5 requests with 54k–65k prompts and 32-token chunks delivered 43–48 tok/s across the complete request, 49–52 when subtracting measured prefill, and 58–61 during native decode. The 54,376-token request generated 2,295 tokens in 47.74 seconds, of which 37.61 seconds were native decode and 3.55 seconds prefill. Time outside both native timers was 5.74–6.59 seconds across the three requests, equivalent to roughly 90–110 ms per configured decode chunk when spread across the whole request. This residual includes request bookends.

The contemporaneous `cointos-inference` journal shows a median of 74 ms from one detokenize response to the next think stream's response headers over ten regular cycles. That interval covers step turnaround and control requests before decode begins. During the live samples one local request was running, zero were queued, and draft acceptance was about 73–75%. The logs and telemetry establish overhead and slower native decode, without isolating an internal Halogen bottleneck or indicating that speculation was disabled.

A generated 54k prompt through the same scheduler produced 71.5 native tok/s with reasoning and 76.9 with visible code, 256 tokens each. Their rendered contexts differed by 36 tokens, and another job joined during the code run. This shows both samples fell short of the 84 native tok/s target and does not isolate output type as the cause of the ordinary-turn rate. Broader results belong to [[what/is/the/native/inference/qualification.md]].

Native qualification receipts explain why draft acceptance alone is insufficient. Short code yielded 4.06 committed tokens per speculative round at 48.25 ms per round (84.2 tok/s), long code 3.75 at 49.07 ms (76.4 tok/s), and short prose 2.09 at 36.63 ms (57.0 tok/s). The prose rounds were faster yet committed fewer tokens. These are separate workloads. Live telemetry publishes acceptance percentage without round duration and committed tokens per round, so it cannot distinguish those mechanisms on the ordinary turns. Evidence: the `code`, `long_code`, and `prose` MTP receipts in `~/.local/state/halogen-trial/results`.

Evidence: numeric scheduler metric receipts at 18:25:59, 18:26:46 and 18:27:23 AEDT, generated `qualification-decode-*` receipts at 18:29:26 and 18:30:29, and the `cointos-inference` journal at 18:25:20–18:25:29. Code owners are `cointos_scheduler/control_socket.py`, `halogen_control.py`, and `service.py`.
