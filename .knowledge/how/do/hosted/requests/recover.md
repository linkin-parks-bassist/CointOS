---
status: green
revised_at: "2026-12-02T12:06:25+00:00"
---

Hosted request backends use ordinary OpenAI-compatible HTTP requests and streaming, without native GPU preemption. Transient refusal, rate limiting or a truncated SSE response does not establish completion. The scheduler records interrupted/uncertain inference and retries transient failures with paced backoff; native retained tool results and accepted inputs survive controller replacement.

Finite positive Retry-After seconds or HTTP dates supply a minimum provider delay, even above the configured maximum client backoff. Malformed and nonfinite hints are ignored. Retry waits remain interruptible by explicit pause/stop/delete holds, which refuse further inference rather than causing a retryable response. Hosted event injection respects provider response boundaries.

Worker retry_at clocks wake the idle worker even when no new SQLite commit occurs; pidfd/inotify readiness alone cannot provide a timed retry. Truly idle or paused workers retain commit-driven waiting. The canonical scheduler ledger remains the execution authority.

Generated test_hosted_request_recovery.py covers 429/503, dropped streams, holds during backoff, provider delay bounds, controller replacement with retained tool outputs, hosted event boundaries and a real standard OpenCode runner against a loopback provider. Related recovery, pidfd and injection tests passed on the host without GPU inference. A bounded generated-text request through the configured OpenCode Go/DeepSeek backend returned the expected marker in 1.12 seconds; hosted-smoke.json under the qualification directory retains numeric evidence. These checks establish mechanism recovery and a healthy hosted path; they do not reproduce a prolonged vendor outage.

`inference_health.py` records observed request success and failure separately from model discovery. Known model-unavailable or access-refused errors, including expired/revoked ChatGPT sign-in and rejected or reused OAuth refresh tokens, block that execution’s automatic retries until explicit resume; native session and unfinished inputs remain retained. Other errors emit `inference.failed` while retaining paced recovery. Identical categories coalesce per input. Boot-time model rejection follows the same path. Backend health is durable and exposed by `/backends`; failures exclude that backend from routing for five minutes, then availability becomes unknown and a new attempt may test it. Successful native completion clears the exclusion. Advertisement alone never establishes success.

A native-wait progress watchdog samples canonical history every 15 seconds and emits `inference.stalled` after configurable `inference_stall_seconds` (default 300) without progress. It reports once per progress interval, resets on new progress, and suspends during event waits or pauses. It does not cancel long generations or tools. These inference events and daemon failures reach the owning job’s ordinary parent lifecycle subscription even when its derived phase stays unchanged. Error events carry bounded categories rather than transcript payloads.

Evidence: `tests/scheduler/test_inference_health.py`, `test_worker_recovery.py`, `test_lifecycle_push.py` and `tests/cointos/test_job_lifecycle.py` cover model rejection, retry suppression, availability feedback, watchdog reset and durable parent delivery.
