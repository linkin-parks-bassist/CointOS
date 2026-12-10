---
status: green
revised_at: "2026-12-10T12:10:39+00:00"
---

Local-inference scheduling exposes effective `weight` (positive finite lottery weight) and `priority` (integer) across CointOS agent tools. Per `how/are/scheduling/priorities/configured.md`, **`weight` decides local-inference lottery slice share** (class defaults: persistent identities `1000`, interactive `100`, ephemera `2`); **`priority` is compatibility-only for lottery selection** and matters only alongside `weight` in local admission slot ordering and preemption.

- **Visibility**: `session_info` returns the caller's effective `priority`, `weight`, and `priority_control_enabled`; `list_ephemera` and `ephemeral_status` return each owned child's effective `priority` and `weight` (preferring live runtime values when observed, falling back to stored options/defaults). Visibility covers self and owned children only (never cross-identity scheduling numbers).
- **Runtime control**: `set_priority({id?, priority?, weight?})` updates the caller's own execution (when `id` is omitted) or an owned ephemeral child (by ID or generated name; cross-owner updates and external interactive sessions are refused). It pushes the change live through the scheduler's `POST /instances/<id>/configuration` endpoint (updating both instance state and admission tiers) and persists the updated values on the CointOS identity or ephemeral record.
- **Operator switch**: controlled by `allow_agent_priority_control` in the CointOS profile config (default `true`) and standard `agent_tools` grants. When `allow_agent_priority_control` is `false`, `set_priority` is omitted from `tools/catalog` and direct calls are refused while read-only visibility remains active.

Evidence: `cointos/service.py`, `cointos/tool_views.py`, `cointos/mcp.py`, `cointos/tool_results.py`, and `tests/cointos/test_priority_control.py`.
