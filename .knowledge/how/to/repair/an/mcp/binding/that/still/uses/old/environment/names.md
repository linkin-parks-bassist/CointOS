---
status: green
revised_at: "2026-12-04T00:01:37+00:00"
---

Retained scheduler executions can carry the original `AGENT_EVENTS_URL` and `AGENT_EVENTS_TOKEN` keys in the frozen CointOS MCP environment. The current bridge prefers `COINTOS_URL` and `COINTOS_TOKEN` and accepts the older names when the current keys are missing. Fresh bindings use the current names.

A bridge build without compatibility fails when listing tools and may report `'COINTOS_TOKEN'` in native connection metadata. Diagnose using the stored key names and per-server native state. Keep credential values out of output. Once the compatible bridge is installed, let the worker's monitor reconnect the existing server in the same station directory. Verify native `cointos` status is connected and an authenticated catalog request works for the caller. For explicit jobs, check that the catalog contains `complete_job`. The reconnect preserves the execution and native session.

When the binding has neither valid pair, correct its credentials or explicitly rebind the registered station through the identity binding API to regenerate the environment. Use the profile's actual CointOS URL and a stable binding operation ID.

A binding repair restores future tool access. For events already processed during an outage, see [[how/to/recover/events/an/agent/never/answered/after/an/mcp/outage.md]]. If the live catalog works but the model calls an unknown tool, check the rendered startup guidance and its owners for obsolete tool names.
