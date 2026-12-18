---
status: green
revised_at: "2026-12-18T10:00:13+00:00"
---

Direct-provider (`mode:opencode`) workers receive prepared startup instructions through `cointos_scheduler/native_context_plugin`, registered in their private OpenCode configuration. Before prompt admission or recovery, `worker.prepare_native_context` atomically writes `request.context.instructions` to `native-context.json`; `COINTOS_NATIVE_CONTEXT` points the plugin there. Its native `context` hook inserts the instructions once into the system context on each provider request, including followups. Invalid/missing context files fail visibly rather than silently continuing with generic instructions.

This path is necessary because OpenCode's direct providers bypass the scheduler inference gateway where local/request backends normally receive context projection. It fixes identity, parent-chain, knowledge-tree and startup instructions reaching the provider; it does not implement gateway-style history trimming for direct providers. Native direct-provider history remains retained by OpenCode.

The same plugin registers `tool.hook('execute.after')` and replaces completed non-image `file` content parts in tool results with a visible text note naming the file and recommending text extraction such as `pdftotext`. Image file parts and other result fields are preserved. This keeps PDF/document bytes returned by the built-in `read` tool out of retained history, where providers such as GitHub Copilot reject file content parts (HTTP 400 `invalid_request_body`, `type has to be either 'image_url' or 'text'`). `tests/scheduler/test_native_context_file_parts.py` covers the plugin contract and a real native read round against a generated provider; sessions that already retained such file parts are not rewritten.

`tests/scheduler/test_native_direct_context.py` starts real installed OpenCode against a generated local provider and checks first and followup provider requests for exactly one prepared identity block. The test failed without the plugin and passes with it. A plugin registration must name a package directory containing `index.mjs` and `package.json`, rather than the `.mjs` file alone.

Existing workers keep their loaded Python, plugin and native configuration until replacement; [[how/do/scheduler/workers/adopt/code/updates.md]] owns deployment constraints. No protected private worker needs restarting to qualify the isolated provider fixture.
