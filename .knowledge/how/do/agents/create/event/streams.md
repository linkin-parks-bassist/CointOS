---
status: green
revised_at: "2026-12-30T21:20:05+00:00"
---

Persistent agents, managed jobs and interactive OpenCode/Codex sessions expose `create_stream`, `configure_source`, `list_sources` and `remove_source` through CointOS MCP. Stream creation alone starts no producer or wake. Set `burst_seconds: 10` on `create_stream` to suppress repeated headers for adjacent events as described in [[how/does/event/history/enter/agent/context.md]]. Zero keeps every header. To send the full rendered body, pass `truncate: false` on `create_stream`. Reapply with `true` to restore clipping. See [[how/does/event/preemption/work/in/opencode.md]] for default-on interruption in interactive OpenCode. Owners can set `preempt: false` via `create_stream` to wait for the next model call. Omission preserves an existing choice. Operators can change any stream with `PATCH /streams/<id>` and `{"preempt":false}` or `{"preempt":true}`. This folder watch uses ordinary steering.

```json
{"name":"create_stream","arguments":{"id":"project.files","preempt":false}}
{"name":"configure_source","arguments":{"id":"project.watch","kind":"filesystem","stream":"project.files","path":"incoming","glob":"*.txt"}}
{"name":"subscribe_events","arguments":{"streams":["project.files"]}}
```

Use unique resource IDs. Save durable handling instructions in the owning project or personal tree. The creator may subscribe to owned streams without changing execution configuration or subscription ceilings. `emit_event` publishes into existing granted streams. Subscription type/equals filters and delivery_mode use ordinary delivery policy; condition/result_stream configure evaluators under [[how/do/agentic/event/triggers/work.md]].

`configure_source` supports filesystem(path,glob,file,initial), timer(one of at/daily/every_seconds/cron plus timezone/missed/message/when), metric(when,trigger,for_seconds,cooldown_seconds,message), startup(message), and plugin(plugin,parameters). Existing paths determine file versus directory automatically; file:true hints at an absent file. Plugins require controller-registered modules, defaults and configurable parameters; agents cannot replace authority fields or import arbitrary modules. Telegram ingress requires separately authorized exclusive bot configuration.

Persistent identities own resources and their ephemera inherit grants. Managed interactive children and external sessions need no identity row: resources belong to their stable job/session origin, protecting sources from siblings. Subscriptions use synthetic owner plus execution. External-session subscriptions are disabled on disconnect; sources remain configured until [[how/do/idle/ephemera/expire.md]] applies. Re-registering the same session restores resource ownership; subscribe again to resume delivery. Registration notices, fresh scratch orientations and session_info explain this workflow and locate public knowledge. Refresh tools/list after controller upgrades.

Source edits retain cursors for unchanged producers, reset generation/cursor for changed producers and discard stale in-flight results. Timing edits reset timer cursors while reminder streams retain ownership/locality. `remove_source` disables a producer while retaining receipts/cursors. `list_sources` returns owned summaries and health. `list_subscriptions` and `list_streams` group generated lifecycle rows. Use `detail=true` for full visible rows or `stream` to select one. Filter subscriptions and sources by `enabled`. Nested jobs cannot list parent subscriptions. Poll failures remain visible and retry.

Filesystem baselines are captured before acceptance so files arriving immediately afterward appear at the first poll. Sampling can miss changes reverted between polls. Explicit read ceilings and protected exclusions apply during configuration and polling. Omitted filesystem_roots gives ordinary user access independently of cwd. Relative paths use station cwd or the external session's registered directory. Ancestor watches prune protected subtrees; reads use no-follow descriptor traversal after resolving targets. Local-only observations require restricted streams. Configuration, subscriptions and cursors survive controller replacement.

`service.py` projects subscriptions and `mcp.py` serializes the array with `json.dumps`. OpenCode 2.4.5 Code Mode can filter before returning. In a synthetic native run, explicitly returning 652 lifecycle rows sent 51,200 bytes plus a truncation notice to the provider (33,567 Qwen4 tokens). Returning `.length` sent just `652`. Raw MCP size can overstate model input.

`test_opencode_integration.py` covers file delivery, ownership, sibling isolation, protected roots, reconnect and disablement across both external harnesses. `test_external_spawn_contract.py` covers managed interactive children. Resource and source tests cover baseline races, cursor recovery and edits. Both live stdio harnesses passed create, configure, subscribe, file delivery, list and disable. A QFN/OpenCode watch survived controller downtime.
