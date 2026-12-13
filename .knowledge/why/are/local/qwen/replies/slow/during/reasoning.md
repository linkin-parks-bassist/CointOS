---
status: green
revised_at: "2026-12-13T08:47:13+00:00"
---

Professional can spend minutes generating internal reasoning before taking any action. Check scheduler chunk delta types and elapsed time alongside Telegram receipts and execution admission. On 13 December 2026 AEDT, the 19:35:03 input preceded a 19:38:49 receipt. The generation ending just before delivery spent 214 seconds emitting 12,972 reasoning deltas. From 19:39:27 to 19:44:44 another generation emitted 20,465 reasoning deltas and no visible content or tool call. Of the overlapping 80-character windows in that reasoning stream, 33.7% repeated an earlier window, compared with 1.2% in the preceding 12,972-delta example. This distinguishes repetitive generation from lengthy but varied reasoning. Follow-up messages reached running state within two seconds.

The sampled Qwen4 reader had no reasoning_budget. cointos_scheduler/reasoning.py defines effort caps but apply_reasoning_cap has no production caller in the checked repository. chat.py prepares a closing marker for a supplied budget. Verify enforcement through actual generation and subsequent tool execution before relying on a cap. This diagnosis is specific to active reasoning streams.
