---
status: green
revised_at: "2026-12-04T06:59:46+00:00"
---

Tool declaration changes publish durable system.tools/tools.changed metadata with an opaque canonical catalog version. Core schemas, provider declarations and existing grant-scope changes determine the version, including station cwd/filesystem/read/write/knowledge/protected-root grants. A failed optional provider catalog contributes an unavailable marker without disabling core tools. Credentials and actor births do not manufacture updates. Version and cursor commit atomically.

Authenticated POST /tools/version returns version/seq independently of execution activity. Actor credentials may follow GET /events?stream=system.tools&after=N&follow=1; this grants only public catalog metadata, not private streams. SSE heartbeats and replay cursors support reconnection.

The MCP bridge follows this stream mechanically and emits standard tools/list_changed notifications. Connected OpenCode clients re-fetch their caller-scoped catalog in the same session. Transient failures preserve the last cache. The bridge retries a refused HTTP connection for up to ten seconds before returning an error. A refused connection precedes admission, so the same request can be retried safely. Event text never defines tools. An offline agent loads the current catalog on normal start.

system.tools does not create model-facing subscriptions by default. Catalog refresh must not wake dormant persistent agents or ephemera, start inference, or cause a user acknowledgement. Existing automatic system.tools subscriptions are disabled and pending automatic deliveries cancelled. Explicit subscribe_events opt-in remains possible and clears the automatic-default marker so maintenance respects it. Already-admitted inputs retain their original receipts.

Other streams marked system:true and public_metadata:true retain default subscriptions for existing/new agents and future streams. Disabled opt-out tombstones survive maintenance; private lifecycle streams are not broadcast. Job-origin subscriptions follow incarnation without duplication. Their model-facing observations still use the ordinary event policy, independently of mechanical tool refresh.

Publication wakes the single outbox owner after commit. Pause/stop/delete and locality checks remain in the normal delivery path.

Evidence: service.py and mcp.py; tests/test_tool_events.py verifies catalog updates without default model deliveries and explicit subscription behavior. The native generated refresh test verifies catalog re-fetch without replacing the session; SSE/catalog tests require no GPU inference.
