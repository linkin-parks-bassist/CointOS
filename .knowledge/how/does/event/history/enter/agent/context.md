---
status: green
revised_at: "2026-12-17T22:11:24+00:00"
---

Persistent identities own `agent.json`, a personal knowledge tree and durable event files independently of their station; `how/does/agent/startup/load/personal/knowledge/tree/instructions.md` specifies personal startup. Ephemera own job folders and explicitly delegated event scopes; a parent-tree read grant does not delegate chat/event archives or persona.

Cold-start history defaults to uniform inclusion of every accepted model-facing event delivered to that agent. `context.delivered_event_ids` selects from `deliveries` and `subscriptions` (excluding sinks, condition evaluations, `spawn`/`respawn` actions and other executions' ephemeral deliveries), and `disclosure.readable` filters delivery, refresh, respawn and delegated spawns. Optional `event_history.exclude` (`stream` or `stream_prefix` plus optional `equals`) suppresses noisy operational streams such as `agent.lifecycle.` ticks that would crowd out work messages. Optional `event_history.include` is additive only for non-delivered archive streams such as `telegram.ID.history`, never a restriction on delivered events. `max_events` and `trim_events` control shared chronological batch rotation (append until threshold, then trim a front batch), always retaining the current input once. Coin bundles live-subscribe to `telegram.ID.receipts`/`telegram.message.delivered` so inbox and sent copies share one window; generated fixtures use 20/7.

Briefs use `[#42 2026-11-25T20:46:40+11:00 voice partial @mic] turn left`. Every managed, Codex and OpenCode header shows the sequence and original occurrence time with local date, seconds and UTC offset. Missing or invalid clocks display `time-unknown`. Pass `read_event(id=42)` for the full record including the original ID. String IDs still work. Reads require the caller’s own or delegated archive. Telegram briefs retain message IDs and reply context within `event_history.max_event_chars` (default 8192). History and retries omit preparation clocks and archive paths.

Durable storage and selected model context are separate: rotation does not purge archives, deterministic rendering keeps reusable prefixes ahead of current data, `context/window.json` records selected IDs, and omitted `event_history` projects only the current event.

Cold persistent context-v1 selection establishes an episode from startup and selected history. `continuation_seconds` defaults to 900 in `agent.json`, letting recent inputs retain the original prefix and native assistant/tool trace (logical continuation, not physical KV residency: `when/should/persistent/agents/reuse/working/context.md`). Compaction summaries remain authoritative, injected events join active traces without repeating the window, and ephemeral packets set `preserve_native_history:true` (`tests/test_ephemeral_context_preservation.py`).

Configuration and startup are read at delivery, while ongoing episodes keep their admitted prefix. Execution-binding changes require rebinding; policy fields can change without it, null optional fields use defaults, and admitted packets stay frozen across retries. `include_event_history` delegates the parent's scope to a job and survives replacement. Evidence: `context.py`, `context_control.py`, `lifecycle.py`, `retention.py`, `tests/cointos/test_context.py` and `tests/cointos/test_uniform_event_history.py`. [Episode projection](how/must/event/windows/preserve/cache/reuse.md) also applies to direct native UI prompts.

![[what/does/cointos/compare/before/admitting/a/delivery/to/an/agent.md]]
