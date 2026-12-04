---
status: green
revised_at: "2026-12-04T04:06:17+00:00"
---

`cointos/health_sidecar.py` and `cointos/messenger.py` run as independent user services without scheduler/CointOS dependency coupling. The host configuration prefers `opencode/gemini-4-neon` for first responders and escalations. Its launcher uses the shared router over configured native backends, with hosted choices before local fallback; absent a snapshot, fallback metadata includes `opencode-go/deepseek-v4.1-flash`. An access-refused incident excludes its failed provider for that diagnostic. An error-only first response tries the next approved candidate, including when the native CLI exits zero. Text, reasoning or a tool attempt ends automatic replay. Local inference is a final optional fallback rather than a dependency. how/does/the/model/router/recover/from/an/unusable/first/response.md owns qualification. Diagnostic commands set KT_ACTOR=cointos-health; its per-root CointOS grant preserves root denies and force-private protections. Same-user processes can still signal or modify these services.

![[how/does/the/health/guardian/restore/user/services.md]]

Sidecar configuration is `~/.config/cointos/health-sidecar.json`; messenger configuration is separate. Durable health events are appended locally and mirrored to `system.health` best-effort. Journal, memory-PSI and scheduler-SSE watchers complement 60-second HTTP/event-round-trip, D-state, delivery/request-age, push-health, memory and warm-context KV probes. Clean inference stops never authorize outage suppression. Journal rules separate `inference.compaction_storm` (PING silence with compaction evidence such as `compact_stall`) from `inference.engine_wedge` (PING silence without it, e.g. a HIP launch failure) (`d99c895b`). Stall and hanging-request probes skip instances recorded `paused`/`stopped`/`deleted`/`complete`, since telemetry keeps parked jobs `running` with frozen progress (`7ed628c8`, `044bc7d5`). Hanging detection excludes running requests in `wait_after_requests` while both `blocking_wait` and `awaiting_event` are true. Queued/new inputs and disarmed waits retain detection; idle state alone never excludes work.

Noncritical alerts use a five-minute per-target cooldown; advisory KV/memory alerts floor at 15 minutes. Launches have a two-minute global cooldown and two normal slots. Critical alerts bypass cooldowns and may use one reserved extra slot only when no critical diagnostic already occupies capacity. A short crash floor prevents immediate critical respawn loops. Non-advisory alerts bypass a preceding advisory global cooldown; skipped non-advisory alerts do not stamp per-target cooldowns.

Surviving `cointos-health-diag-*.scope` units are adopted on startup and refreshed before spawning. Durable event IDs recover their keys/severities. Every scope counts separately toward concurrency, including legacy duplicates; recovered keys also prevent duplicate launches. Enumeration failure or unidentified survivors defer new launches. Adopted scopes are never stopped by adoption/reaping and leave accounting only after systemd reports them gone. Scope isolation alone does not preserve accounting across restarts.

![[how/does/health/diagnostic/escalation/stay/bounded.md]]

After every failure, diagnostics persist through restoration, root-cause repair and a regression check. Failed escalation never ends that obligation. Reports, restarts and temporary recovery do not establish completion. Routine repairs remain silent; report only durable ongoing incidents, material information David ought to know, or failures that cannot currently be fixed. State current impact and blockers without repeated unchanged alerts; continue repair after reporting. Diagnostics retain ordinary user privileges and private knowledge. Instructions forbid stopping inference or treating another agent's stop as maintenance. Historical invalid suppression belongs to why/did/gufo/profiling/take/cointos/offline.md. Messenger uses bearer authentication and durable retry. CLI health, service controls, notifications, dashboard and logs remain available.

Replies: [[how/to/reply/to/a/health/sidecar/diagnostic.md]]. Evidence: sidecar, guardian and messenger modules and tests; live checks must preserve inhabited services.


![[how/does/the/health/sidecar/follow/local/inference/backend/switches.md]]

![[how/do/exhausted/inference/fallbacks/notify/the/operator.md]]
