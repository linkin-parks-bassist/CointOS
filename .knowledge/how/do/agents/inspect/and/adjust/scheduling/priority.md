---
status: green
revised_at: "2026-12-10T12:24:15+00:00"
---

Local-inference scheduling uses one positive finite `priority` value (no separate `weight` field). Per `how/are/scheduling/priorities/configured.md`, `priority` governs both lottery slice share (class defaults: persistent identities `1000`, interactive `100`, ephemera `2`) and local admission slot ordering/preemption.

- **Visibility**: `session_info` returns the caller's effective `priority` and `priority_control_enabled`; `list_ephemera` and `ephemeral_status` return each owned child's effective `priority` (preferring live runtime values when observed, falling back to stored options/defaults). Visibility covers self and owned children only (never cross-identity scheduling numbers).
- **Runtime control**: `set_priority({id?, priority})` updates the caller's own execution (when `id` is omitted) or an owned ephemeral child (by ID or generated name; cross-owner updates, external interactive sessions, non-positive priorities, and removed `weight` arguments are refused). It pushes the change live through the scheduler's `POST /instances/<id>/configuration` endpoint and persists the updated `priority` on the CointOS record (and `agent.json` for persistent identities).
- **Operator switch**: controlled by `allow_agent_priority_control` in the CointOS profile config (default `true`) and standard `agent_tools` grants. When `allow_agent_priority_control` is `false`, `set_priority` is omitted from `tools/catalog` and direct calls are refused while read-only visibility remains active.

Evidence: `cointos/service.py`, `cointos/tool_views.py`, `cointos/mcp.py`, `cointos/tool_results.py`, and `tests/cointos/test_priority_control.py`.
