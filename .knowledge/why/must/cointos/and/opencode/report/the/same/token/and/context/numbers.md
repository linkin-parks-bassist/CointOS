---
status: green
revised_at: "2026-12-01T19:11:35+11:00"
---

David does not accept discrepancies between what CointOS and OpenCode report for the same quantity. Any count, limit or percentage both systems show (context usage, context window, output limit, token rates) must use the same numerator and denominator, so one number never reads two ways. Context usage is measured against the full backend `context` window, as OpenCode does (how/does/proactive/context/rollover/work.md).

Generation speed is per agent, never one global figure across mixed local and hosted agents. Each completed request records `generation_tps` in `cointos_scheduler/metrics.py`: native decode tokens over decode seconds for local runs, otherwise output tokens over the time after the first output token. Each agent's metrics average their own `generation_tps_avg`; totals carry no speed. Live telemetry reports `local_generation` (`cointos/telemetry.py`): the sum of every active local agent's `active_decode_tps`, shown as the dashboard's Local Generation headline.

Hosted context sizes must come from the provider rather than a guess; the source (provider APIs, which report limits only for some providers such as GitHub Copilot, or OpenCode's model catalog) awaits David's choice. Until then `cointos_scheduler/discovery.py` still assigns discovered hosted providers `context: 131072` and `output: 32768`, although their real windows are 200K to 1M tokens.

Other known divergences:
- Default output limits disagree when a backend shape omits `output`: `cointos_scheduler/local_client.py` tells OpenCode 8192, while `cointos_scheduler/control_socket.py` and `discovery.py` use 32768.
- Unverified: rollover reads the instance's most recent request usage, which may be an OpenCode `small_model` title/summary call rather than the main conversation.
