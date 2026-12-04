---
status: green
revised_at: "2026-12-04T06:09:57+00:00"
---

Agents choose an exact backend ID from `list_backends` for each `spawn_ephemeral` call. The `cointel` profile enables `require_explicit_spawn_backend`, which rejects missing values and selectors before admitting an agent-tool job. On stations with hosted options, choosing local requires a recent budget view that includes both the local ID and hosted choices, plus a `model_choice` explanation. Local-only stations can directly select a local ID. Internal and legacy callers may still use omission or `auto` to select the configured or inherited local backend.

For an agent-tool hosted spawn, inspect `list_backends(budget=true)` for the intended station, then submit the exact backend ID with `model_choice` within five minutes. Explain the task needs, model capability and budget in `model_choice`. Direct scheduler and operator workflows retain their explicit selection controls. Fresh jobs' automatic first-response alternatives are local. Parent and station grants and scheduler admission apply to explicit requests and fallback.

Use `global:how/to/route/subagents.md` for the decision procedure and David's editable preferences. See [[how/to/inspect/model/choices/and/live/provider/capacity.md]] for the discovery and budget contract.
