---
status: green
revised_at: "2026-12-28T04:33:11+00:00"
---

Use authenticated HTTP via cointos_scheduler.client. Model context limits apply independently of the disabled aiohttp body cap. Prefill waits check closed HTTP transports every 0.1 seconds and cancel their scheduler futures before first output; native work yields at safe chunk boundaries. POST /instances binds a handle to backend/station; POST /instances/ID/inputs admits text with mode inject (default) or queue. /capabilities advertises execution_protocol:2, input modes, context/history versions, lifecycle_policy, execution_status_versions:[1], control_protocol:1 and lifecycle_push_versions:[1].

For controller-only /background jobs see [[how/to/run/background/gpu/commands/with/the/scheduler.md]].

GET /instances?summary=1 returns IDs, states, sessions and PIDs. POST /execution-summaries accepts an ids array for [[what/does/the/cointos/dashboard/show.md]]. Missing executions are omitted. GET /instances/ID/status supplies atomic lifecycle metadata and optional authority control_sequence. Under /instances/ID, GET /requests returns full inputs and POST /control accepts stable id/action and optional authority/sequence. See [[how/does/the/controller/remain/responsive/during/sqlite/contention.md]].

![[what/owns/execution/lifecycle/state.md]]

Creation chooses priority, station, backend and lifetime persistent or job. completion:explicit jobs span turns. IDs reject changed reuse. Workers get bound credentials; backend keys remain controller-side. Fresh jobs may carry backend_fallbacks; inputs carry allowed_providers and expected_backend admission fences. how/does/the/model/router/recover/from/an/unusable/first/response.md owns fallback. local_only rejects hosted inference. Compatible backend edits refresh the retained runner/session and invalidate inference replay; unsafe configuration faults remain confined to the affected instance. Explicit POST /binding (also /backend) takes stable id/backend and optional station while stopped, validates locality, permits same-backend station repair with unfinished work, requires settled inputs for changing backend, preserves the native session/creation receipt and increments inference generation.

The default driver is opencode. driver:external binds independently running applications to /v1/chat/completions without creating a worker or accepting /inputs. how/do/external/clients/use/scheduler/inference.md owns its client identity, private launcher and provider migration.

context-v1 projects startup/history at the exact native input boundary. preserve_native_history:true retains prior user/assistant/tool turns; repeated text selects the latest boundary. Optional continuation_seconds retains recent anchored episodes; direct-runtime default is zero. Cache prefixes end before the wake; adapters forward only nonempty proper prefixes. Empty-wake packets must succeed without recovery. Compaction follows the active episode and retains working summaries/startup; how/does/scheduler/compaction/preserve/the/active/episode.md owns rendered transcripts and cache isolation. GET /context exposes counts/digests; historical seeding/export is separate.

inject admits active-session input and starts idle work. Local reasoning/output may yield while preserving tool protocol; hosted responses retain provider boundaries. queue waits for another turn except when waking a blocking wait; how/does/blocking/wait/preserve/native/admission/authority.md owns after_requests/native admission. Compaction defaults on; POST /configuration applies changes at a quiet retained-session restart. Only local inference accepts false. GET /transcript and /session-export prefer live export and refuse stale snapshots on live failure.

context.exhausted preserves terminal evidence independently of upper subscriptions. GET /events?follow=1&channel=lifecycle&after=N streams durable filtered lifecycle records with kernel SQLite notifications/cursors; polling remains available. Controller replacement preserves workers/transcripts; one controller owns a root at a stable URL. Stop/delete preserve files/receipts. Paced retries return retryable failure rather than permanent receipt dead ends; no receipt promises exactly-once external effects.

Request adapters use OpenAI-compatible transport; step adapters declare actual preemption/cache capabilities. upstream_scheduler:true explicitly forwards request backends concurrently. Locality grants no native capability. GET /metrics exposes whitelisted numeric usage/timings, marking missing provider counters unavailable.

![[how/does/private/retention/work.md]]

how/does/native/station/confinement/preserve/cwd/and/history.md owns cwd/grants/relocation. Managed workers disable project config. Unattended human-input handling is owned by how/do/unattended/workers/avoid/interactive/prompts.md. Native MCP metadata uses GET /api/mcp; connection uses POST /api/experimental/mcp/{server}/connect. Recheck empty early lists. GPU throughput and sustained outage qualification remain open.
