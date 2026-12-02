---
status: green
revised_at: "2026-12-02T10:47:11+00:00"
---

Direct-provider (`mode:opencode`) workers receive prepared startup instructions through `cointos_scheduler/native_context_plugin`, registered in their private OpenCode configuration. Before prompt admission or recovery, `worker.prepare_native_context` atomically writes `request.context.instructions` to `native-context.json`; `COINTOS_NATIVE_CONTEXT` points the plugin there. Its native `context` hook inserts the instructions once into the system context on each provider request, including followups. Invalid/missing context files fail visibly rather than silently continuing with generic instructions.

This path is necessary because OpenCode's direct providers bypass the scheduler inference gateway where local/request backends normally receive context projection. It fixes identity, parent-chain, knowledge-tree and startup instructions reaching the provider; it does not implement gateway-style history trimming for direct providers. Native direct-provider history remains retained by OpenCode.

`tests/scheduler/test_native_direct_context.py` starts real installed OpenCode against a generated local provider and checks first and followup provider requests for exactly one prepared identity block. The test failed without the plugin and passes with it. A plugin registration must name a package directory containing `index.mjs` and `package.json`, rather than the `.mjs` file alone.

Existing workers keep their loaded Python and native configuration until replacement; [[how/do/scheduler/workers/adopt/code/updates.md]] owns deployment constraints. No protected private worker needs restarting to qualify the isolated provider fixture.
