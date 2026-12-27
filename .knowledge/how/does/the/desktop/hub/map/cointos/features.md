---
status: green
revised_at: "2026-12-27T10:47:44+00:00"
---

Target coverage for [[what/is/the/cointos/desktop/hub/design.md]]. Routes below come from `cointos/service.py` (handle and _chat), dashboard.py and chat.py. The live loopback page exposes Working now, Agents, Upcoming, Activity, Runtime totals and action dialogs. The Android preview uses /dashboard/chat/{agents,messages,overview,metrics}. The read-only overview selects identity id/actual_phase/desired_phase and enabled unfinished schedule id/label/next_due. The following dashboard and administration routes remain separate from phone access. See [[what/is/the/desktop/hub/implementation/plan.md]].

## Phone chart projection

GET `/dashboard/chat/metrics` takes no parameters and uses the same chat access and Origin checks as overview. The no-store 200 response has this shape:

```json
{"window_seconds":120,"bucket_seconds":1,"samples":[{"at":1798368451,"decode_tps":0.0,"prefill_tps":0.0}],"gauges":{"gpu_busy_percent":1.0,"gpu_temp_c":51.0,"gpu_power_w":70.088,"gpu_clock_mhz":808.0,"ram_used_bytes":100509638656,"ram_resident_bytes":126788456448,"ram_total_bytes":132565577728,"admission_headroom_bytes":7990652960}}
```

While visible, poll about once per second and replace the point at the same integer Unix second (floor). Keep the rolling 120 seconds on the client. The server returns only the latest sample from the scheduler stream. Both numbers are aggregate tokens/s before the browser's 1.2-second exponential smoothing. Inactive phases yield zero. Sampling can miss brief bursts. Unavailable stream data yields `samples:[]` (gap). Standard chat errors have no guaranteed chart body.

Gauges come from the latest dashboard telemetry snapshot. Each value can independently be null. GPU units are percent (0–100), °C, watts and MHz. Memory uses integer bytes. Display resident RAM (includes cache), falling back to used RAM (total minus available). Signed admission headroom comes from scheduler memory accounting; negative means a shortfall.

## Local dashboard session

- Overview reads /dashboard/data, /dashboard/metrics and /dashboard/stream. Follow [[what/does/the/cointos/dashboard/show.md]] for graph, host memory, GPU headroom, models, live shares, cached tokens, queues, errors, source health and probe semantics. Link runtime faults to affected work. Adjust generation batch and time slice through /dashboard/scheduler when supported.
- Agent actions under /dashboard: viewer opens the retained console; control/ID/{pause,resume,stop} and pause-all/resume-all show scope and confirmation. Offer hereditary pause separately. Spawn previews owner, station and backend before posting to spawn; follow the returned job. Keep legacy message as one-way notice; discover-models refreshes inventory. See [[how/does/the/desktop/hub/chat/work.md]] for conversations.

## Administration requires separate authority

- People: /identities list/create, ID/context, spawn-stations, local-agent, self-wake budget/usage, backend or binding and backend-policy. Show /stations directories, tools and filesystem grants beside create/update. /backends/discover refreshes models. Explain provider exclusions before a switch.
- Jobs: /ephemera detail, results and backend-policy. Both resource families support pause/resume/stop/delete. Show /controls intent separately from observed revision. /external_sessions covers registration, inbox and disconnect.
- Timeline: /streams → /sources and /source_status → /subscriptions → /evaluations → /deliveries. Offer producer setup for files, startup, timers, Telegram and plugins; edit contacts, delivery mode and filters. Warn before disabling/removing subscriptions cancels pending work. Trace semantic conditions from candidate through evaluator to derived event. Inspect /events by cursor, follow or publish; relate /mailboxes messages and /sinks to transport receipts.
- Calendar: show local and source timezone, recurrence, owner, next due and last outcome. Distinguish timer publications from /scheduled_jobs create, pause/resume and delete. Link each run to its child.
- Diagnostics: /health, /checks, /metrics, /publication_conflicts, manual /tick and /events/import. Migration checks /imports/check before staging /imports and activating. Retain CLI handoff/export and caller-bound /tools workflows where no operator endpoint exists. Never impersonate a worker.
