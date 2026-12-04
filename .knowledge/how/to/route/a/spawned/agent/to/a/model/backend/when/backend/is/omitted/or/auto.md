---
status: green
revised_at: "2026-12-04T02:19:06+00:00"
---

Omit `backend` or pass `"auto"` or `"local_default"` to start a child on permitted local inference. The local router uses the configured or inherited local default and the cached GPU resource snapshot. Task hints, queue pressure and hosted station defaults do not introduce hosted inference for these selectors.

The spawn parent chooses hosted inference by passing an exact backend ID from `list_backends(budget=true)` for the intended station. Legacy explicit hosted selectors `hosted_default`, `hosted_fast` and `hosted_smart` resolve through configured router tiers. Fresh jobs' automatic first-response alternatives are local. Parent and station grants and scheduler admission apply to explicit requests and fallback.

Use `global:how/to/route/subagents.md` for the decision procedure and David's editable preferences. See [[how/to/inspect/model/choices/and/live/provider/capacity.md]] for the discovery and budget contract.
