---
status: green
revised_at: "2026-12-04T07:12:38+00:00"
---

Managed OpenCode keeps `runtime/default` as the routing ID. At native worker launch, its display name comes from the local serving endpoint when the endpoint reports one model. The configured model name supplies the fallback. The display name does not select a model or change the inference route.

For a retained server, change only the `providers.runtime.models.default.name` field in that instance’s generated `opencode.json` and use the native `opencode --server URL reload` command with the instance’s credential. Verify the `runtime/default` model name through `/api/model` scoped to the station directory, and compare the native server PID and session ID. OpenCode applies the reload at a safe step boundary.
