---
status: green
revised_at: "2026-12-10T12:01:51+00:00"
---

Local-inference scheduling exposes effective `priority` (integer) and `weight` (positive finite lottery weight) across CointOS agent tools:

- **Visibility**: `session_info` returns the caller's effective `priority`, `weight`, and `priority_control_enabled`; `list_ephemera` and `ephemeral_status` return each owned child's effective `priority` and `weight` (preferring live runtime values when observed, falling back to stored options/defaults).
- **Runtime control**: `set_priority({id?, priority?, weight?})` updates the caller's own execution (when `id` is omitted) or an owned ephemeral child (by ID or generated name; cross-owner updates and external interactive sessions are refused). It pushes the change live through the scheduler's `POST /instances/<id>/configuration` endpoint (which updates both instance state and admission tiers) and persists the updated values on the CointOS identity or ephemeral record.
- **Operator switch**: controlled by `allow_agent_priority_control` in the CointOS profile config (default `true`) and standard `agent_tools` grants. When `allow_agent_priority_control` is `false`, `set_priority` is omitted from `tools/catalog` and direct calls are refused while read-only visibility remains active.

Evidence: `cointos/service.py`, `cointos/tool_views.py`, `cointos/mcp.py`, `cointos/tool_results.py`, and `tests/cointos/test_priority_control.py`.
