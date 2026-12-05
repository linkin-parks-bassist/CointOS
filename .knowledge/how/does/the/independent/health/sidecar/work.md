---
status: green
revised_at: "2026-12-05T06:38:32+00:00"
---

`cointos/health_sidecar.py` and `cointos/messenger.py` run as independent user services without scheduler/CointOS dependency coupling. Both diagnostic roles prefer OpenCode Go on halomit. `excluded_providers` filters stale snapshots and explicit diagnostic preferences. Its launcher uses the shared router over configured native backends, with hosted choices before local fallback; absent a snapshot, fallback metadata includes `opencode-go/deepseek-v4.1-flash`. An access-refused incident excludes its failed provider for that diagnostic. An error-only first response tries the next approved candidate, including when the native CLI exits zero. Text, reasoning or a tool attempt ends automatic replay. Local inference is a final optional fallback rather than a dependency. how/does/the/model/router/recover/from/an/unusable/first/response.md owns qualification. Diagnostic commands set KT_ACTOR=cointos-health; its per-root CointOS grant preserves root denies and force-private protections. Same-user processes can still signal or modify these services.

![[how/does/the/health/guardian/restore/user/services.md]]

Sidecar configuration is `~/.config/cointos/health-sidecar.json`; messenger configuration is separate. Durable health events are appended locally and mirrored to `system.health` best-effort. Journal, memory-PSI and scheduler-SSE watchers complement 60-second HTTP/event-round-trip, D-state, delivery/request-age, push-health, memory and warm-context KV probes. Explicit maintenance procedure: [[how/to/approve/a/bounded/cointos/maintenance/outage.md]]. Journal rules separate `inference.compaction_storm` (PING silence with compaction evidence such as `compact_stall`) from `inference.engine_wedge` (PING silence without it, e.g. a HIP launch failure) (`d99c895b`). Stall and hanging-request probes skip instances recorded `paused`/`stopped`/`deleted`/`complete`, since telemetry keeps parked jobs `running` with frozen progress (`7ed628c8`, `044bc7d5`). Hanging detection excludes running requests in `wait_after_requests` while both `blocking_wait` and `awaiting_event` are true. It also counts an open `session.tool.called` as activity until its declared timeout elapses (`65d117ec`), so a tool that overruns its own bound still alerts. Queued/new inputs and disarmed waits retain detection; idle state alone never excludes work.

Noncritical alerts use a five-minute per-target cooldown; advisory KV/memory alerts floor at 15 minutes. Launches have a two-minute global cooldown and two normal slots. Critical alerts bypass cooldowns and may use one reserved extra slot only when no critical diagnostic already occupies capacity. A short crash floor prevents immediate critical respawn loops. Non-advisory alerts bypass a preceding advisory global cooldown; skipped non-advisory alerts do not stamp per-target cooldowns.

Surviving `cointos-health-diag-*.scope` units are adopted on startup and refreshed before spawning. Durable event IDs recover their keys/severities. Every scope counts separately toward concurrency, including legacy duplicates; recovered keys also prevent duplicate launches. Enumeration failure or unidentified survivors defer new launches. Adopted scopes are never stopped by adoption/reaping and leave accounting only after systemd reports them gone. Scope isolation alone does not preserve accounting across restarts.

![[how/does/health/diagnostic/escalation/stay/bounded.md]]

Diagnostics continue through service restoration, root-cause repair and a regression check, including after a failed escalation. OpenCode launches and replies use `run --auto`, which auto-approves permission prompts while honoring explicit denies. Diagnostics run with ordinary user privileges and private knowledge. Report material unresolved incidents or blockers once, then continue repair. The diagnostic must keep inference running and respect operator holds and maintenance authority. The earlier suppression failure is documented in why/did/gufo/profiling/take/cointos/offline.md. Messenger uses bearer authentication and durable retry.

Replies: [[how/to/reply/to/a/health/sidecar/diagnostic.md]]. Evidence: sidecar, guardian and messenger modules and tests; live checks must preserve inhabited services.


![[how/does/the/health/sidecar/follow/local/inference/backend/switches.md]]

![[how/do/exhausted/inference/fallbacks/notify/the/operator.md]]
