---
status: green
revised_at: "2026-12-05T05:41:03+00:00"
---

The independent health sidecar sends a Telegram notification directly through the existing messenger when it receives a final request.failed event with retrying:false. This happens after the worker’s bounded credential recovery and permitted fallback sequence; no diagnostic model is needed to deliver the notification.

The message contains the execution ID, input ID, backend and bounded failure category. Raw provider errors, credentials, prompts and transcripts are excluded. Earlier native.error/inference.failed observations do not send this final-failure notification. Existing diagnostics and parent lifecycle delivery continue separately.

The scheduler SSE cursor advances after handling. If delivery raises an error, the event remains eligible for replay; the messenger also retains its existing durable outbound spool. A repeated event at or below the saved cursor does not notify again. Dry-run mode sends no Telegram message.

GitHub Copilot is excluded outside the real ~/Work subtree by both router filtering and scheduler backend admission, so it is unavailable as a personal-project fallback.

Evidence: cointos/health_sidecar.py handle_runtime_event/send_telegram; cointos_scheduler/worker.py final request.failed fields; tests/cointos/test_native_error_sidecar.py covers notification, private-error exclusion, replay suppression and retry after delivery failure. tests/scheduler/test_native_credential_retry.py covers credential retry and fallback order.


Live delivery through send_telegram and the configured messenger returned ok:true with spooled:false after service activation on 3 December 2026. This verifies the outbound notification transport; the terminal-event trigger is covered by the generated sidecar tests.
