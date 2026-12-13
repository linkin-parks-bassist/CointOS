---
status: green
revised_at: "2026-12-13T08:48:04+00:00"
---

Professional can spend minutes generating internal reasoning before taking any action. Check scheduler chunk delta types and elapsed time alongside Telegram receipts and execution admission. On 13 December 2026 AEDT, the 19:35:03 input preceded a 19:38:49 receipt. The generation ending just before delivery spent 214 seconds emitting 12,972 reasoning deltas. From 19:39:27 to 19:44:44 another generation emitted 20,465 reasoning deltas and no visible content or tool call. Across 83,153 reasoning characters, 33.7% of sliding 80-character windows repeated earlier text, versus 1.2% in the preceding long example. Every full window starting at offset 60,000 or later repeated. Follow-up messages reached running state within two seconds.

The inference process defaulted to temperature 0.6, top_k 40 and top_p 0.95. The [model card](https://huggingface.co/Qwen/Qwen4-35B-A3B#best-practices) recommends 1.0, 20 and 0.95 for thinking. Lower temperature can reinforce repetition. Request overrides and the initial trigger remain unverified. Compare repeated trials on the same prefix before attributing causality.

The sampled Qwen4 reader had no reasoning_budget. cointos_scheduler/reasoning.py defines effort caps but apply_reasoning_cap has no production caller in the checked repository. chat.py prepares a closing marker for a supplied budget. Verify enforcement through actual generation and subsequent tool execution before relying on a cap. This diagnosis is specific to active reasoning streams.
