---
status: green
revised_at: "2026-12-21T05:28:47+00:00"
---

`cointos/transports.py` keeps a bounded `attempt_errors` list (`{attempt, at, error}`, capped at 10) on every effect for failed or uncertain attempts alongside `attempts`. When an effect finally succeeds after retries, its `receipt_stream` event carries `attempts` (1 on first try) and any `attempt_errors`, so receivers and operators can tell that an at-least-once retry may have produced duplicate external messages (for example a Telegram `sendMessage` HTTP timeout where the original request did reach the chat). `cointos/context.py` renders a delivery brief with `[attempt N; earlier attempts may have been delivered too]` when `attempts > 1`.

Evidence: `cointos/transports.py`, `cointos/context.py`, and `tests/cointos/test_transport_recovery.py` (`test_receipt_and_effect_expose_retry_attempts_for_duplicate_detection`, `test_first_try_receipt_reports_single_attempt_without_error_history`).
