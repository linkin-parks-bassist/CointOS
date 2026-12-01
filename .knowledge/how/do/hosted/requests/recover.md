---
status: green
revised_at: "2026-12-01T16:54:13+11:00"
---

Hosted request backends use ordinary OpenAI-compatible HTTP requests and streaming, without native GPU preemption. Transient refusal, rate limiting or a truncated SSE response does not establish completion. The scheduler records interrupted/uncertain inference and retries eligible work with paced backoff; native retained tool results and accepted inputs survive controller replacement.

Finite positive Retry-After seconds or HTTP dates supply a minimum provider delay, even above the configured maximum client backoff. Malformed and nonfinite hints are ignored. Retry waits remain interruptible by explicit pause/stop/delete holds, which refuse further inference rather than causing a retryable response. Hosted event injection respects provider response boundaries.

Worker retry_at clocks wake the idle worker even when no new SQLite commit occurs; pidfd/inotify readiness alone cannot provide a timed retry. Truly idle or paused workers retain commit-driven waiting. The canonical scheduler ledger remains the execution authority.

Generated test_hosted_request_recovery.py covers 429/503, dropped streams, holds during backoff, provider delay bounds, controller replacement with retained tool outputs, hosted event boundaries and a real standard OpenCode runner against a loopback provider. Related recovery, pidfd and injection tests passed on the host without GPU inference. A bounded generated-text request through the configured OpenCode Go/DeepSeek backend returned the expected marker in 1.12 seconds; hosted-smoke.json under the qualification directory retains numeric evidence. These checks establish mechanism recovery and a healthy hosted path; they do not reproduce a prolonged vendor outage.
