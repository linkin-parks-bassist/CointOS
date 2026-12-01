---
status: green
revised_at: "2026-12-01T18:30:02+11:00"
---

David does not accept discrepancies between what CointOS and OpenCode report for the same quantity. Any count, limit or percentage both systems show (context usage, context window, output limit, token rates) must use the same numerator and denominator, so one number never reads two ways. Context usage is measured against the full backend `context` window, as OpenCode does (how/does/proactive/context/rollover/work.md).

Known remaining divergences, pending David's decision on fixing them:
- `cointos_scheduler/discovery.py` assigns discovered hosted providers `context: 131072` and `output: 32768` unless `default_context`/`default_output` are set, while OpenCode uses each model's real limits.
- Default output limits disagree when a backend shape omits `output`: `cointos_scheduler/local_client.py` tells OpenCode 8192, while `cointos_scheduler/control_socket.py` and `discovery.py` use 32768.
- `cointos_scheduler/metrics.py` `tokens_per_second` divides by wall time including queueing and prefill, so it is lower than OpenCode's tok/s.
- Unverified: rollover reads the instance's most recent request usage, which may be an OpenCode `small_model` title/summary call rather than the main conversation.
