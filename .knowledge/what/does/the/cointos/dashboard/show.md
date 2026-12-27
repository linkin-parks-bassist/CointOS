---
status: green
revised_at: "2026-12-27T23:17:37+00:00"
---

The loopback `/dashboard` reads top to bottom: GPU activity, current work, agent roster and recent events. It shows only what someone would act on (what/information/does/david/reject/on/the/cointos/dashboard.md). Its skeleton is rigid: fixed-size panels and rows that scroll inside, with every text line cut by an ellipsis rather than wrapping (how/does/the/cointos/dashboard/keep/a/rigid/layout.md).

**Data arrival.** Agent, job and host state comes from the `/dashboard/data` snapshot, fetched initially, after manual actions and whenever a pushed change arrives; nothing polls on a timer, and requests never overlap. Live decode throughput, content-free agent activity wakes (`event: activity` from the scheduler tracker) and upper-layer commit notifications (`event: state` from the SQLite watcher) are pushed over `/dashboard/stream`, along with host gauges. Pushed changes debounce for 60 ms and refresh with `fresh=1` so the two-second snapshot cache cannot serve pre-change state; hidden tabs wait until visible. Snapshot reads do not trigger a refresh. With an unchanged upper database and WAL, the dashboard reuses the stored projection. A single scheduler `POST /execution-summaries` supplies live phases, request counts, running request IDs, activity and revisions. Older schedulers can serve individual status reads. See [[why/does/the/dashboard/consume/cpu.md]]. The snapshot endpoint remains for initial/manual reads and API consumers (how/is/live/local/decode/throughput/measured.md).

**Header.** Agent activity and counts of jobs and interactive sessions grouped by running, queued, waiting or retrying, a connection pill, and Chat, [Authenticate](how/does/cointelamateur/request/sudo/via/askpass.md), Message, Spawn job and a More menu (pause all, resume all, rediscover models), or "Read-only".

**Local inference.** The headline is live decode throughput in tok/s, which falls to 0.0 when nothing decodes. Below it are the stream's status, local requests in progress or the last local activity, and a two-minute chart with no axis labels; its caption gives the window's peak. A side column shows GPU busy, temperature, power and clock, OS memory in use, GPU admission headroom, native model weights or explicitly labelled configured request-mode models. Scheduler health is independent of step controls: request mode shows online, while native scheduler settings offer Adjust. Request-mode prefill is shown only when observed progress supports it; decoding can be established from streamed output.

**Working now.** Who is working, on what, and what they are doing now (what/does/the/working/now/panel/show.md).

**Agents.** Snapshots exclude deleted identities and jobs. Local rows show configured models when available. Each row shows its state (with its live share while decoding), model, the latest completed request's tokens and cached share, and Console, Message, Pause or Resume, and Stop. Clicking a name opens details. Stop and the bulk actions ask for confirmation.

**Bottom row.** Upcoming lists pending schedules by due time with recurrence. Activity lists recent events except health probes, collapses consecutive repeats, and names the agent or job. Runtime totals shows requests, cache reuse, request time, tokens, source health and the last health probe.

**Rules.** On unified-memory hosts, omit swap and BIOS VRAM carveouts. OS MemAvailable is not GPU admission headroom, and model weights are never added to OS RAM totals. Red is reserved for errors, offline states and faults. Live rates never sum per-slice speeds. Unknown telemetry stays unavailable.

**Data.** `cointos/dashboard.py` derives activity from the newest 5,000 events: per-agent and per-job `last_active`, `lifecycle.recent`, `health.last_probe_at`, and `health.alerts` (for API consumers). From payloads it reads only the `job`, `identity` and `execution` IDs. Each execution carries whitelisted `activity` and its running turn's `trigger`. `tests/cointos/test_dashboard.py` covers this projection.
