---
status: green
revised_at: "2026-12-11T00:23:24+00:00"
---

CointOS operates with David's absolute "Little engine that could" resilience policy: keep authorized work moving through recoverable problems, visibly report adjustments, and continue with good defaults rather than terminating with "unsupported".

**Compatibility belongs at input boundaries.** Do not scatter refusals throughout the codebase or reject a usable request solely for capitalization of a recognized protocol enum. Normalize such values once, tolerate irrelevant metadata, and default unusable optional controls with a visible warning. Do not lowercase arbitrary user content, tool names or case-sensitive identifiers. Tests must demonstrate useful completion through actual CointOS components and realistic client defaults, not merely assert that variations are rejected.

**Apply across layers:**
- Optional settings and capabilities degrade boundedly to supported neutral defaults. Preserve prefilled KV when possible; report adjustments through `inference.setting_adjusted` or logs. This includes sampling settings, optional logprobs and unsupported attachments.
- Transient transport/runtime faults use structured retryable errors, bounded retries and stable operation IDs. Restart recovery must preserve accepted effects.
- Agents adapt within the authorized task instead of giving up at the first recoverable snag.

**Preserve honest outcomes, explicit holds and real boundaries.** Never fake success, hide a fallback, ignore a user hold, expose protected data or bypass parentage. Keep checks that prevent corrupt token/cursor state or misattributed operations. Never retry the same rejected payload indefinitely; surface persistent loops to diagnostics.
