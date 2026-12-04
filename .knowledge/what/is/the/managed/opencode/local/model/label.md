---
status: green
revised_at: "2026-12-04T07:17:45+00:00"
---

Managed OpenCode keeps `runtime/default` as the routing ID. At native worker launch, its display name comes from the local serving endpoint when the endpoint reports one model. The configured model name supplies the fallback. `local_provider_name` sets the provider display label, which is `Strix Halo` on halomit and `local` by default. The display name does not select a model or change the inference route.

For a retained server, update `providers.runtime.name` or `providers.runtime.models.default.name` in that instance’s generated `opencode.json` and use the native `opencode --server URL reload` command with the instance’s credential. Verify the `runtime/default` model name through `/api/model` scoped to the station directory, and compare the native server PID and session ID. OpenCode applies the reload at a safe step boundary.
