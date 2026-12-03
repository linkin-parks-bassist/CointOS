---
status: green
revised_at: "2026-12-03T01:49:24+00:00"
---

Persistent agents, managed jobs and interactive OpenCode/Codex sessions expose `create_stream`, `configure_source`, `list_sources` and `remove_source` through CointOS MCP. Stream creation alone starts no producer or wake. For a folder task call:

```json
{"name":"create_stream","arguments":{"id":"project.files"}}
{"name":"configure_source","arguments":{"id":"project.watch","kind":"filesystem","stream":"project.files","path":"incoming","glob":"*.txt"}}
{"name":"subscribe_events","arguments":{"streams":["project.files"]}}
```

Use unique resource IDs. Save durable handling instructions in the owning project or personal tree. The creator may subscribe to owned streams without changing execution configuration or subscription ceilings. `emit_event` publishes into existing granted streams. Subscription type/equals filters and delivery_mode use ordinary delivery policy; condition/result_stream configure evaluators under [[how/do/agentic/event/triggers/work.md]].

`configure_source` supports filesystem(path,glob,file,initial), timer(one of at/daily/every_seconds/cron plus timezone/missed/message), startup(message), and plugin(plugin,parameters). Existing paths determine file versus directory automatically; file:true hints at an absent file. Plugins require controller-registered modules, defaults and configurable parameters; agents cannot replace authority fields or import arbitrary modules. Telegram ingress requires separately authorized exclusive bot configuration.

Persistent identities own resources and their ephemera inherit grants. Managed interactive children and external sessions need no identity row: resources belong to their stable job/session origin, protecting sources from siblings. Subscriptions use synthetic owner plus execution. External-session subscriptions are disabled on disconnect; sources remain configured. Re-registering the same session restores resource ownership; subscribe again to resume delivery. Registration notices, fresh scratch orientations and session_info explain this workflow and locate public knowledge. Refresh tools/list after controller upgrades.

Source edits retain cursors for unchanged producers, reset generation/cursor for changed producers and discard stale in-flight results. Timing edits reset timer cursors while reminder streams retain ownership/locality. `remove_source` disables a producer while retaining receipts/cursors. `list_sources` returns owned summaries/status; `list_subscriptions` returns caller subscriptions, with filters, enabled state and delivery policy. Nested jobs cannot list parent subscriptions. Poll failures remain visible and retry.

Filesystem baselines are captured before acceptance so files arriving immediately afterward appear at the first poll. Sampling can miss changes reverted between polls. Explicit read ceilings and protected exclusions apply during configuration and polling. Omitted filesystem_roots gives ordinary user access independently of cwd. Relative paths use station cwd or the external session's registered directory. Ancestor watches prune protected subtrees; reads use no-follow descriptor traversal after resolving targets. Local-only observations require restricted streams. Configuration, subscriptions and cursors survive controller replacement.

Live qualification of both stdio harnesses against the reloaded controller exposed 20 tools and passed create/configure/subscribe/native file delivery/list/disable; fixture sources were disabled afterward.

Evidence: `test_opencode_integration.py` covers both external harnesses, file delivery, ownership, sibling isolation, protected roots, reconnect and disablement. `test_external_spawn_contract.py` covers managed interactive children; resource/source tests cover baseline races, cursor recovery and edits. Earlier bounded local QFN/OpenCode qualification demonstrated an ongoing filesystem watch across controller downtime, with accepted Telegram effects; it did not qualify all sources or actual Telegram polling.
