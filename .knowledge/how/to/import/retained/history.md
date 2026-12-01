---
status: green
revised_at: "2026-11-25T14:43:22+11:00"
---

Scheduler history import is an explicit compatibility mechanism, separate from Amateur's selected event-history architecture. The user requires event history selected by per-agent configuration and batch front-trimming; the sibling event-context owner and how/must/event/windows/preserve/cache/reuse.md govern that design. Treat native transcript transfer as a separate compatibility operation, not as the event-window implementation.

POST /instances history field accepts openai-text.v1 completed user/assistant messages with string content and optional nonnegative finite at timestamps, or opencode.projected.v1 native info/messages retaining completed tool records. Related forks and unsupported formats are refused. history.py validates/projects the seed; worker.py imports only when the native session is absent, exports and verifies the exact message prefix, and marks history_imported before admitting work. The seed is data and must not replay historical effects. GET /instances/ID/session-export exports through authenticated administration without its password.

The generated tests/test_history.py case used a real private OpenCode server with a scripted provider. Two historical messages imported with no provider request; a subsequent explicit request included both in context. This establishes a narrow import mechanism, not completed migration, complete tool-history coverage or Coin-equivalent KV reuse.
