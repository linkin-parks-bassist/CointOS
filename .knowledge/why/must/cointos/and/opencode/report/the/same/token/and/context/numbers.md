---
status: green
revised_at: "2026-12-04T05:05:28+00:00"
---

David does not accept discrepancies between what CointOS and OpenCode report for the same quantity. Any count, limit or percentage both systems show (context usage, context window, output limit, token rates) must use the same numerator and denominator, so one number never reads two ways. Context usage is measured against the full backend `context` window, as OpenCode does (how/does/proactive/context/rollover/work.md).

OpenCode may display the last successful request's usage while a later request is already larger. A 65% display therefore does not prove the failed rendered prompt fit. For the diagnosed local refusal, previous usage was 83,469/131,072 tokens, while the failed rendered prompt was 136,549 tokens. The gateway had bypassed the durable episode for a direct UI prompt with no active scheduler request, resurrecting older turns; a 51,220-character transcript tool result also enlarged that history. The gateway now preserves the episode for direct UI input and rejects oversized rendered prompts before native prefill. The denominator remains the real full window.

Generation speed is per agent, never one global figure across mixed local and hosted agents. Each completed request records `generation_tps` in `cointos_scheduler/metrics.py`: native decode tokens over decode seconds for local runs, otherwise output tokens over the time after the first output token. The dashboard Agents table shows each agent's prefill and decode EWMAs as Typical speed, separately from the live decode rate in its State column. Each completed request updates only phases with a positive timing sample, at weight 0.25 per sample. Prefill uses the engine’s processed prompt tokens over prefill seconds. Totals do not aggregate rates across agents. Live telemetry reports `local_generation` (`cointos/telemetry.py`): the sum of every active local agent's `active_decode_tps`, shown as the headline of the dashboard's Local inference panel.

Hosted context sizes must come from the provider rather than a guess; the source (provider APIs, which report limits only for some providers such as GitHub Copilot, or OpenCode's model catalog) awaits David's choice. Until then `cointos_scheduler/discovery.py` still assigns discovered hosted providers `context: 131072` and `output: 32768`, although their real windows are 200K to 1M tokens.

Other known divergences:
- Default output limits disagree when a backend shape omits `output`: `cointos_scheduler/local_client.py` tells OpenCode 8192, while `cointos_scheduler/control_socket.py` and `discovery.py` use 32768.
- Unverified: rollover reads the instance's most recent request usage, which may be an OpenCode `small_model` title/summary call rather than the main conversation.
