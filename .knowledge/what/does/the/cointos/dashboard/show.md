---
status: green
revised_at: "2026-12-04T05:05:06+00:00"
---

The loopback `/dashboard` reads top to bottom in the order an operator asks questions: is anything wrong, what is the GPU doing, what are the agents doing, what other work is open, and what happened recently. It refreshes every three seconds while the tab is visible, and requests never overlap.

**Header.** The sticky header carries a one-line summary of who is working, the live/stale/offline/paused state (so a disconnect never shifts layout), and Message, Spawn job and a More menu (pause all, resume all, rediscover models).

**Attention.** The attention list shows "Nothing needs attention" when it is empty. Otherwise it lists faults first: an unreachable scheduler runtime, exhausted agents, agents stopped or failed against a desired active state, messages queued for an agent that is not running, negative or low (under 4 GiB) GPU admission headroom, a GPU at 90 °C or more, failing event sources, enabled schedules overdue by more than two minutes, jobs failed in the last day, alert-type events from the last hour, a health sidecar silent for over five minutes, and unapplied control intents. Pending deliveries to the `__interactive__` pseudo-target are not a backlog and are not flagged.

**Local inference.** The headline is the summed live local decode rate (`local_generation`), or Prefilling, Queued or Idle with the last local activity. A client-side sparkline holds the last six minutes of that rate. Each active local instance gets a lane with its live phase and token counts. The footer shows the loaded model's weights and the scheduler settings with an Adjust form. A side column shows GPU busy, temperature, power and clock, OS memory in use, and GPU admission headroom.

**Agents.** Each persistent identity row shows its state (live phase and rate while active), model, typical prefill and decode EWMAs, the latest completed request's tokens and cached share, open and total jobs (clicking filters the job list), and Console, Message, Pause or Resume, and Stop. Stop and the bulk actions ask for confirmation. Clicking a name expands station, MCP servers, compaction, request counts, runtime revision, instance and pending counts.

**Jobs and sessions.** Running and Waiting jobs share one table, sorted by recent activity. Live external Codex/OpenCode sessions appear in a compact grid. Finished jobs collapse to counts and are found through search, which covers every job.

**Bottom row.** Upcoming lists enabled schedules by due time; finished one-off timers and disabled schedules are hidden and counted. Activity lists recent events except health probes, collapses consecutive repeats, and names the agent or job. Runtime totals shows requests, cache reuse, request time, tokens, source health and the last health probe.

**Rules.** On unified-memory hosts, omit swap and BIOS VRAM carveouts. OS MemAvailable is not GPU admission headroom, and model weights are never added to OS RAM totals. Red is reserved for errors, offline states and faults, never running work. Live telemetry (current phase, live decode rate, token progress) stays separate from completed-request EWMAs and latest-request counts. Unknown telemetry stays unavailable.

**Data.** `cointos/dashboard.py` derives these fields from the newest 5,000 events, because the events table has no time index: per-agent and per-job `last_active`, `lifecycle.recent` (id, type, time, publisher and subject ID), `health.last_probe_at` and `health.alerts` (alert-type counts for the last hour). From payloads it reads only the `job`, `identity` and `execution` IDs. Schedules carry `finished` for fired one-off timers, and refused control intents are terminal. `tests/cointos/test_dashboard.py` covers this projection.
