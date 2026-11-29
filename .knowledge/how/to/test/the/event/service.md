---
status: green
revised_at: "2026-11-25T20:19:44+11:00"
---

Run ../agent-runtime/.venv/bin/python -m unittest discover -s tests -v after installing both sibling packages. Tests use generated workspaces/state and isolated KT registries. Existing Coin logs, live agents/bots, personal/work directories and private configurations are excluded from fixtures and hosted review copies. GPU inference is not the test strategy.

Public HTTP fixtures cover publication replay/conflict, attribution, addressed inboxes, held delivery, child scopes, station/Personal grants, schedules and cursor atomicity. Recovery suites cover staged creation, frozen child admission, lost input acknowledgement across replacement, ordered command watermark rebasing, newer holds, rebind rollback/convergence, source supervision, lifecycle cursor replay and paced at-least-once transport retry. Accepted effect receipts are not re-executed.

Native integration uses isolated OpenCode daemons, real runtime/event HTTP and MCP with scripted OpenAI-compatible provider replies. Push tests use long normal polling intervals to verify event-driven parent completion and reconnect deduplication. Startup tests assemble real generated personal knowledge and check explicit Telegram send_message guidance while preserving persona. Dashboard tests and generated desktop/mobile browser checks cover public metadata, controls/auth, rendering and no token form.

These establish mechanisms, not autonomous model judgment, independent GPU/cache throughput or sustained hosted-provider reliability. Live deployment outcomes belong to their migration owners; a past user-confirmed reply does not prove the currently pending request replied. Inspect authoritative acceptance receipts and actual output separately from command acknowledgement. Delete generated runtime executions during cleanup.
