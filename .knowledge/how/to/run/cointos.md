---
status: green
revised_at: "2026-12-30T23:13:33+00:00"
---

CointOS and the CointOS Scheduler can be installed together in the same Python 3.11+ environment from this repository: `.venv/bin/pip install -e .`. CointOS can also run without the scheduler when agents use externally hosted backends, but a local execution profile starts the scheduler first. `examples/events.json` points to the scheduler's public URL/token and chooses the global knowledge tree. Run from this repository:

```bash
.venv/bin/cointos-service serve --root ~/.local/state/cointos --config examples/events.json
```

The default address is `127.0.0.1:4220`. HTTP bodies are not constrained by aiohttp's default 1 MiB limit. Retain its state root and address across replacement because station MCP callbacks bind that address. Its private root token authenticates administration; per-execution HMAC tokens authenticate agent tools. Only one controller owns a root.

Resource guardrails: `systemd/cointos@.service` enforces `MemoryMax=1536M`, `CPUQuota=100%`, `MALLOC_ARENA_MAX=2`, and `Restart=always` (deliberately avoiding `MemoryHigh`, which counts SQLite page cache in cgroup v2 and wedges HTTP/SSE handling in `__mem_cgroup_handle_over_high` D-state). Inside `cointos/service.py`, `background()` also runs a 30s RSS watchdog (`COINTOS_MAX_RSS_MB` / `config['max_rss_mb']`, default 1024 MiB) that runs `gc.collect()` + `malloc_trim(0)` and exits cleanly (`75`) for systemd restart if RSS remains above cap.

`GET identities` separates `desired_state` from `execution_status`; `GET ephemera` reads scheduler phase/revision and `GET controls` exposes pending/applied/superseded/refused intents. Spawn defaults, titles/names, `list_ephemera`, and control grants are owned by `how/do/spawned/agents/choose/defaults/and/report/lifecycle.md`.

Use `cointos-service call ACTION --token-file ~/.local/state/cointos/token --json JSON` for POST and omit `--json` for GET. POST stations with `id`/`directory` and optional `tools`/`filesystem_roots`/`local_only`; `what/is/a/station.md` defines cwd versus actual grants. Identity creation materializes `agent.json` and private startup leaves, with explicit knowledge grants. Edit source/type behavior in the personal tree and `startup_knowledge`/`event_history`/`delivery`/`compaction`/`context_reset_threshold` settings in `agent.json`; execution binding changes require an explicit rebind.

POST streams with an `id`; subscriptions carry `id`/`stream`/`target`, optional `type` and `equals` dotted-field filters. Live handling defaults to `inject`; stream/subscription `delivery_mode` and per-agent `stream_event_delivery`/`event_delivery` choose `inject` or `queue`. PATCH supports delivery policy and subscription `enabled`; DELETE subscriptions cancels pending deliveries. Exhaustion respawn is a default removable subscription. New local agents default to compaction off, including scheduled ephemera. Hosted agents require it. Sources carry `id`/`kind`/`stream` plus source config (filesystem, timer, startup, telegram, or plugin).

POST events with `stream`/`type`/`payload` and optional `id`/`causation`. GET events supports `stream`, `after`, and `follow=1` SSE. Agents receive `list_backends`, `list_streams`, `list_sources`, `list_subscriptions`, `emit_event`, `send_message`, `inbox`, `read_event`, `spawn_ephemeral`, `list_ephemera`, `ephemeral_status`, `control_ephemeral`, `revive_ephemeral`, `read_transcript`, `report_evaluation`, and `read_previous_transcript`. Transcript tools require an explicit turn index or half-open span in every format; implicit and whole-history reads fail. Mutation tools return operation-specific receipts without echoed input bodies. Knowledge operations use the separate normal knowledgetrees MCP. Persistent identities also receive `schedule_event`, `schedules`, and `cancel_schedule`. Read `user.messages` for agent reports; registered `mailbox:NAME` destinations use admin `GET`/`POST mailboxes/NAME/messages`.

The watcher remains a separate supervised profile (`how/to/run/the/supervised/trial.md`). For independent installations use `cointos-console --profile NAME` (`how/to/run/a/profile.md`). For semantic triggers, a subscription adds `condition` and `result_stream`, optionally `evaluator_station`/`evaluator_backend`/`result_type`.
