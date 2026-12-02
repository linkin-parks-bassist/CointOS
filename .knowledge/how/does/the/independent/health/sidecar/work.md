---
status: green
revised_at: "2026-12-02T05:17:26+00:00"
---

`cointos/health_sidecar.py` and `cointos/messenger.py` run as independent user services without scheduler/CointOS dependency coupling. Deterministic probes launch hosted first responders on `opencode-go/deepseek-v4.1-flash`, escalating alarming or complex incidents to `openai/gpt-6.1-sol`. Neither requires local inference. Same-user processes can still signal or modify these services.

The separate `cointos/health_guardian.py` implements a fixed availability loop for root-owned installation using `sudo /usr/bin/python3 scripts/install-health-guardian --user USER --profile PROFILE`. The installer copies a standalone stdlib-only snapshot to `/usr/local/lib/cointos-health-guardian` and installs `/etc/systemd/system/cointos-health-guardian.service`; it never imports the editable checkout or executes model code as root. Every 15 seconds it checks sidecar, messenger, inference, scheduler and CointOS user units, starting unavailable services through `runuser` as their ordinary owner. It preserves activating services, identity holds and sessions; independent failures do not block other checks.

The guardian has `Restart=always`, no start-rate limit, `RefuseManualStop=yes`, root-owned code/unit, reduced OOM preference, memory/CPU limits, read-only system/home mounts and AF_UNIX-only networking. Ordinary users cannot signal its root process or modify installed code; root can override protection. It provides bounded restoration, not immunity from disruption, live-wedge detection or host-failure recovery. Deployment remains blocked on desktop sudo authentication; inspect the system unit before assuming installation. `cointos stop all` cannot disable a deployed guardian; deliberate maintenance requires root administration.

Sidecar configuration is `~/.config/cointos/health-sidecar.json`; messenger configuration is separate. Durable health events are appended locally and mirrored to `system.health` best-effort. Journal, memory-PSI and scheduler-SSE watchers complement 60-second HTTP/event-round-trip, D-state, delivery/request-age, push-health, memory and warm-context KV probes. Clean inference stops never authorize outage suppression.

Noncritical alerts use a five-minute per-target cooldown; advisory KV/memory alerts floor at 15 minutes. Launches have a two-minute global cooldown and two normal slots. Critical alerts bypass cooldowns and may use one reserved extra slot only when no critical diagnostic already occupies capacity. A short crash floor prevents immediate critical respawn loops. Non-advisory alerts bypass a preceding advisory global cooldown; skipped non-advisory alerts do not stamp per-target cooldowns.

Surviving `cointos-health-diag-*.scope` units are adopted on startup and refreshed before spawning. Durable event IDs recover their keys/severities. Every scope counts separately toward concurrency, including legacy duplicates; recovered keys also prevent duplicate launches. Enumeration failure or unidentified survivors defer new launches. Adopted scopes are never stopped by adoption/reaping and leave accounting only after systemd reports them gone. Scope isolation alone does not preserve accounting across restarts.

Diagnostics have ordinary user privileges and private knowledge; notifications default silent except catastrophic/unrecoverable failures. Instructions forbid stopping inference or treating another agent's stop as maintenance. Historical invalid suppression belongs to why/did/gufo/profiling/take/cointos/offline.md. Messenger uses bearer authentication and durable retry. CLI health, service controls, notifications, dashboard and logs remain available.

Evidence: sidecar, guardian, messenger and trial modules; installer and systemd units; `tests/cointos/test_health_sidecar.py`, `test_health_guardian.py`, and `test_messenger_and_cli.py`. Tests use disposable state and mocked scope inventories; live restoration must not interrupt inhabited services.
