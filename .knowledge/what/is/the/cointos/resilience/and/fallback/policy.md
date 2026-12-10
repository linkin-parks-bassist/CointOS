---
status: green
revised_at: "2026-12-10T23:58:36+00:00"
---

CointOS operates with a determined "Little engine that could" resilience attitude (David's absolute policy for CointOS): action requests keep working through recoverable problems, visibly report any fallback or adjustment, and continue with good safe defaults rather than failing terminally with "I refuse" or "unsupported".

**Apply across CointOS layers:**
- **Optional parameters and capabilities**: When a backend rejects an optional setting (for example `presence_penalty`, `frequency_penalty`, `repeat_penalty`, `min_p`, `top_k`, `seed`, `top_p`, optional `logprobs`, or unsupported image attachments), fall back boundedly to safe neutral defaults, preserve prefilled KV state when possible, emit a visible adjustment receipt/warning (`inference.setting_adjusted` / log), and continue serving rather than aborting the turn.
- **Transient transport and runtime faults**: Return structured retryable errors (such as HTTP `503 scheduler_unavailable`), retry boundedly with stable idempotent operation IDs, and keep work converging across restarts without duplicating accepted effects.
- **Agent execution**: When a recoverable snag hits an authorized task, adapt with safe defaults, report what was adjusted, and keep driving toward the requested outcome.

**Hard boundaries preserved:**
- **Honest outcomes**: Never fake success, hide a fallback, or claim unverified completion.
- **Explicit holds and privacy**: Always honor real user/operator holds (`paused`, `stopped`, `deleted`, `--hereditary`), protected-root/disclosure rules, and parentage boundaries.
- **Bounded retries**: Never spin infinitely on identical rejected payloads; surface persistent failure loops to diagnostics.
