---
status: green
revised_at: "2026-12-04T02:38:00+00:00"
---

Omit `backend` or pass `"auto"` or `"local_default"` to start a child on permitted local inference. The local router uses the configured or inherited local default and the cached GPU resource snapshot. Task hints, queue pressure and hosted station defaults do not introduce hosted inference for these selectors.

For an agent-tool hosted spawn, inspect `list_backends(budget=true)` for the intended station, then submit the exact backend ID with `model_choice` within five minutes. Explain the task needs, model capability and budget in `model_choice`. Direct scheduler and operator workflows retain their explicit selection controls. Fresh jobs' automatic first-response alternatives are local. Parent and station grants and scheduler admission apply to explicit requests and fallback.

Use `global:how/to/route/subagents.md` for the decision procedure and David's editable preferences. See [[how/to/inspect/model/choices/and/live/provider/capacity.md]] for the discovery and budget contract.
