---
status: green
revised_at: "2026-11-26T17:13:00+11:00"
---

Install both sibling packages in the same Python 3.11+ environment, for example from agent-runtime: `.venv/bin/pip install -e . -e ../agent-events`. Start the runtime first. examples/events.json points to its public URL/token and chooses the global knowledge tree. Run from this repository:

```bash
../agent-runtime/.venv/bin/agent-events serve --root ~/.local/state/agent-events --config examples/events.json
```

The default address is 127.0.0.1:4220. HTTP bodies are not constrained by aiohttp's default 1 MiB limit. Retain its state root and address across replacement because station MCP callbacks bind that address. Its private root token authenticates administration; per-execution HMAC tokens authenticate agent tools. Only one controller owns a root.

GET identities separates desired_state from execution_status; GET ephemera reads runtime phase/revision and GET controls exposes pending/applied/superseded/refused intents. The runtime integration owner defines control authority. Spawn defaults/control grants are owned by how/do/spawned/agents/choose/defaults/and/report/lifecycle.md.

Use `agent-events call ACTION --token-file ~/.local/state/agent-events/token --json JSON` for POST and omit --json for GET. POST stations with id/directory and optional tools/filesystem_roots/local_only. Omitted tools and filesystem_roots are permissive; what/is/a/station.md defines cwd versus actual grants. Then create identities with id/station/backend/context. Identity creation materializes agent.json and private startup leaves, with explicit knowledge grants. Edit source/type behavior in the personal tree and startup_knowledge/event_history/delivery/compaction settings in agent.json; execution binding changes require an explicit rebind. examples/bootstrap.py performs a local observer setup against an existing disposable directory.

POST streams with an id; subscriptions carry id/stream/target, optional type and equals dotted-field filters. Live handling defaults to inject; stream/subscription delivery_mode and per-agent stream_event_delivery/event_delivery choose inject or queue. PATCH supports delivery policy and subscription enabled; DELETE subscriptions cancels pending deliveries. Exhaustion respawn is a default removable subscription. Native compaction is on unless explicitly disabled for a local agent. Sources carry id/kind/stream plus source config: filesystem path/glob, timer every_seconds or at or daily/timezone, startup, telegram token_env/allowed_users, or plugin module. Telegram polling must have a dedicated authorized bot consumer; nothing is polled by default. Filesystem sampling initially establishes a baseline. Timers default to catch-up; missed=latest coalesces elapsed deadlines.

POST events with stream/type/payload and optional id/causation. GET events supports stream, after and follow=1 SSE. Agents receive list_backends, list_streams, list_sources, list_subscriptions, emit_event, send_message, inbox, read_event, spawn_ephemeral, ephemeral_status, control_ephemeral, report_evaluation, read_previous_transcript. Knowledge operations use the separate normal knowledgetrees MCP. Persistent identities also receive schedule_event, schedules and cancel_schedule. Explicit controller-bound providers add their allowed catalog; the Telegram provider exposes its API catalog and bounded file transfer. Publication targets existing streams and attributes the authenticated execution. Read user.messages for agent reports; registered mailbox:NAME destinations use admin GET/POST mailboxes/NAME/messages.

The watcher remains a separate supervised profile; how/to/run/the/supervised/trial.md owns commands, generated checks and limits.

For independent installations use agent-console --profile NAME; how/to/run/a/profile.md owns generic units, portable imports and guarded transport ownership. No live data belongs in hosted review copies.

For semantic triggers, a subscription adds condition and result_stream, optionally evaluator_station/evaluator_backend/result_type. Subscribe the target to that result stream. Only a confirmed evaluator report with evidence publishes the derived event. Source observations, durable acceptance and target completion are separate receipts.
