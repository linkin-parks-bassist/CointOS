---
status: green
revised_at: "2026-12-04T07:36:14+00:00"
---

The dashboard switched from summing each active local agent's native decode rate to counting tokens actually delivered per wall-clock second. Commit `4a235a7a` changed the headline on 4 December 2026. The old rate omitted non-decode work and could sum multiple agents' rates while they shared the same GPU. One live sample after the rollout gave **56.9 tok/s under the old formula and 42.7 under the new formula**, on the same one-agent job. See [[how/is/live/local/decode/throughput/measured.md]].

Completed Halogen requests with 35k–70k prompts and at least 128 generated tokens show no sustained native slowdown across the rollout on halomit. The scheduler entered service at 18:06:41 AEDT on 4 December.

| Period | Requests | Native median / p90 | Complete-request median | Median after subtracting prefill |
| --- | ---: | ---: | ---: | ---: |
| 3 December | 367 | 64.5 / 79.8 | 39.8 | 50.5 |
| 4 December before rollout | 417 | 64.2 / 79.3 | 44.1 | 53.3 |
| 4 December after rollout, sampled at 18:35 | 20 | 64.8 / 76.9 | 44.4 | 52.9 |

All rates are tok/s. These cohorts compare similar context sizes and include varying workloads. Three ordinary 54k–65k turns at 18:25–18:27 ran at 58–61 native and 43–48 complete-request tok/s. The 54,376-token turn generated 2,295 tokens in 47.74 seconds: 37.61 seconds native decode, 3.55 prefill and 6.59 outside both timers. Its live sample had one local request and an empty queue.

At 32-token chunks, `control_socket.py` checks engine identity and residents, selects the prefix, streams the continuation and detokenizes generated output. The scheduler processes and persists step state. The inference journal at 18:25:20–18:25:29 shows a median 74 ms from one detokenize response to the next think stream's response headers over ten regular cycles.

Native output speed still varies by workload. Retained MTP receipts yield 4.06 committed tokens per round at 48.25 ms for short code (84.2 tok/s), 3.75 at 49.07 ms for long code (76.4), and 2.09 at 36.63 ms for prose (57.0). A generated 54k fixture through the live scheduler gave 71.5 native tok/s reasoning and 76.9 visible code. The rendered contexts differed by 36 tokens and a job joined during the code run. Live acceptance alone cannot distinguish fewer committed tokens per round from slower rounds. See [[what/is/the/native/inference/qualification.md]].

Evidence: numeric `metrics` receipts in the scheduler store, `cointos-inference` journal, and generated `qualification-decode-*` and `~/.local/state/halogen-trial/results` MTP receipts.
