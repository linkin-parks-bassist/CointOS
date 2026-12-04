---
status: green
revised_at: "2026-12-04T07:13:01+00:00"
---

The loopback `/dashboard` reads top to bottom: what the GPU is doing, what the agents are doing, what other work is open, and what happened recently. Its skeleton is rigid: fixed-size panels and rows that scroll inside, with every text line cut by an ellipsis rather than wrapping (how/does/the/cointos/dashboard/keep/a/rigid/layout.md).

**No attention panel.** David rejected a "Needs attention" box at the top, along with alert dismissal, which existed only to clear that box. Each problem shows where its subject lives instead. Exhausted, failed or stopped agents show in their Agents row. An unreachable scheduler shows in Local inference. Low or negative GPU admission headroom and a hot GPU show amber or red in the side column. Overdue schedules show amber in Upcoming. Health alerts and failures show as amber or red events in Activity. Failing event sources and a health sidecar silent for over five minutes show in Runtime totals.

**Data arrival.** Agent, job and host state comes from the `/dashboard/data` snapshot, sampled every three seconds while the tab is visible, and requests never overlap. Live decode throughput is pushed separately over `/dashboard/stream` (how/is/live/local/decode/throughput/measured.md).

**Header.** A one-line summary of who is working, a connection pill (live with the last update time, paused, stale, or offline with click to retry), and Message, Spawn job and a More menu (pause all, resume all, rediscover models), or "Read-only".

**Local inference.** The headline is live decode throughput in tok/s, which falls to 0.0 when nothing decodes. Below it are the stream's status, requests on the GPU (prefilling and waiting counts) or the last local activity, a two-minute chart since page load, and lanes for active local instances with their phase, live share of throughput and token counts. A side column shows GPU busy, temperature, power and clock, OS memory in use, GPU admission headroom, resident model weights, and scheduler settings with Adjust.

**Agents.** Each row shows its state (with its live share while decoding), model, typical prefill and decode EWMAs, the latest completed request's tokens and cached share, open and total jobs (clicking filters the job list), and Console, Message, Pause or Resume, and Stop. Clicking a name opens details: station and directory, MCP servers, compaction, request and pending counts, runtime revision, and identity and instance IDs. Stop and the bulk actions ask for confirmation.

**Jobs and sessions.** One table holds open jobs (running ones marked) and live external Codex/OpenCode sessions. Its footer counts finished jobs; search covers every job and shows the newest 200 matches.

**Bottom row.** Upcoming lists enabled schedules by due time and counts hidden finished one-off timers and disabled schedules. Activity lists recent events except health probes, collapses consecutive repeats, and names the agent or job. Runtime totals shows requests, cache reuse, request time, tokens, source health and the last health probe.

**Rules.** On unified-memory hosts, omit swap and BIOS VRAM carveouts. OS MemAvailable is not GPU admission headroom, and model weights are never added to OS RAM totals. Red is reserved for errors, offline states and faults, never running work. Live telemetry stays separate from completed-request EWMAs and latest-request counts, and live rates never sum per-slice speeds. Unknown telemetry stays unavailable.

**Data.** `cointos/dashboard.py` derives activity from the newest 5,000 events, because the events table has no time index: per-agent and per-job `last_active`, `lifecycle.recent` (id, type, time, publisher and subject ID), `health.last_probe_at`, and `health.alerts` (counts of alert-type events in the last hour, for API consumers). From payloads it reads only the `job`, `identity` and `execution` IDs. Schedules carry `finished` for fired one-off timers, and refused control intents are terminal. `tests/cointos/test_dashboard.py` covers this projection.
