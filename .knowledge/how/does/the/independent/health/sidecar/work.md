---
status: green
revised_at: "2026-12-10T19:44:42+00:00"
---

`cointos/health_sidecar.py` and `cointos/messenger.py` run as independent user services without scheduler/CointOS dependency coupling. Both diagnostic roles prefer OpenCode Go on halomit. `excluded_providers` filters stale snapshots and explicit diagnostic preferences. Its launcher uses the shared router over configured native backends, with hosted choices before local fallback; absent a snapshot, fallback metadata includes `opencode-go/deepseek-v4.1-flash`. An access-refused incident excludes its failed provider for that diagnostic. An error-only first response tries the next approved candidate, including when the native CLI exits zero. Text, reasoning or a tool attempt ends automatic replay. Local inference is a final optional fallback rather than a dependency. how/does/the/model/router/recover/from/an/unusable/first/response.md owns qualification. Diagnostic commands set KT_ACTOR=cointos-health; its per-root CointOS grant preserves root denies and force-private protections. Same-user processes can still signal or modify these services.

![[how/does/the/health/guardian/restore/user/services.md]]

Sidecar configuration is `~/.config/cointos/health-sidecar.json`; messenger configuration is separate. Durable health events are appended locally and mirrored to `system.health` best-effort. Journal, memory-PSI and scheduler-SSE watchers complement 60-second HTTP/event-round-trip, D-state, delivery/request-age, push-health, memory and warm-context KV probes. Explicit maintenance procedure: [[how/to/approve/a/bounded/cointos/maintenance/outage.md]]. Journal rules separate `inference.compaction_storm` (PING silence with compaction evidence such as `compact_stall`) from `inference.engine_wedge` (PING silence without it, e.g. a HIP launch failure) (`d99c895b`). Stall and hanging-request probes skip instances recorded `paused`/`stopped`/`deleted`/`complete`, since telemetry keeps parked jobs `running` with frozen progress (`7ed628c8`, `044bc7d5`). Hanging detection excludes running requests in `wait_after_requests` while both `blocking_wait` and `awaiting_event` are true. It also counts an open `session.tool.called` as activity until its declared timeout elapses (`65d117ec`), so a tool that overruns its own bound still alerts. Queued/new inputs and disarmed waits retain detection; idle state alone never excludes work.

Cache-miss wakes require first output over 300 seconds; [[how/does/the/health/sidecar/distinguish/prompt/growth/from/kv/cache/loss.md]] owns that gate.

Runtime error diagnostic policy: every reported non-success error reaches diagnostic eligibility via the shared lifecycle SSE contract regardless of provider wording (threshold 1 for non-retryable failures, 5 for retryable loops; see inlined operator-notification leaf below). Diagnostic wake and operator notification stay separate so investigating agents remain silent when benign or resolved.

Noncritical alerts use a five-minute per-target cooldown; advisory KV/memory alerts floor at 15 minutes. Launches have a two-minute global cooldown and two normal slots. Critical alerts bypass cooldowns and may use one reserved extra slot only when no critical diagnostic already occupies capacity. A short crash floor prevents immediate critical respawn loops. Non-advisory alerts bypass a preceding advisory global cooldown; skipped non-advisory alerts do not stamp per-target cooldowns.

Surviving `cointos-health-diag-*.scope` units are adopted on startup and refreshed before spawning. Durable event IDs recover their keys/severities. Every scope counts separately toward concurrency, including legacy duplicates; recovered keys also prevent duplicate launches. Enumeration failure or unidentified survivors defer new launches. Adopted scopes are never stopped by adoption/reaping and leave accounting only after systemd reports them gone. Scope isolation alone does not preserve accounting across restarts.

Diagnostic scopes are bounded at `MemoryHigh=8G`, `MemoryMax=10G`, `MemorySwapMax=512M` and `RuntimeMaxSec=1800`. The RAM bounds were raised from 3G/4G after a diagnostic's own scheduler pytest batch reached 6.6 GiB on 2 January 2027 and livelocked the 3G high limit in `mem_cgroup_handle_over_high`, driving host memory PSI to 50%+.

![[how/does/health/diagnostic/escalation/stay/bounded.md]]

`HEALTH_REPAIR_POLICY` supplies standing authority, restart coordination, causal-attribution, and silent-when-benign rules to prompts and private orientations (excluding ~/Work/ and ~/Personal/). Benign RSS growth is not an immediate-restart emergency: planned scheduler/controller tuning restarts must coordinate with active runtime/measurement owners and use the maintenance mechanism while preserving memory wakes. Autonomous reports require a major ongoing problem needing operator action. Existing private orientations require reconciliation when policy changes.

Diagnostics persist through repair and regression verification. OpenCode uses `run --auto` with explicit denies. Messenger retains bearer authentication and durable retry.

Replies: [[how/to/reply/to/a/health/sidecar/diagnostic.md]]. Evidence: sidecar, guardian and messenger modules and tests; live checks must preserve inhabited services.

![[how/does/the/health/sidecar/follow/local/inference/backend/switches.md]]

![[how/do/exhausted/inference/fallbacks/notify/the/operator.md]]
