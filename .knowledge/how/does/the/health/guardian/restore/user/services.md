---
status: green
revised_at: "2026-12-05T06:38:24+00:00"
---

`cointos/health_guardian.py` implements a fixed availability loop for root-owned installation with `sudo /usr/bin/python3 scripts/install-health-guardian --user USER --profile PROFILE`. The installer copies a standalone stdlib-only snapshot to `/usr/local/lib/cointos-health-guardian` and installs `/etc/systemd/system/cointos-health-guardian.service`; it never imports the editable checkout or runs model code as root.

Every 15 seconds it checks sidecar, messenger, inference, scheduler and CointOS user units, starting unavailable services through runuser as their ordinary owner. It preserves activating services, identity holds and sessions. Independent check failures do not block other checks.

The service uses Restart=always, no start-rate limit, RefuseManualStop=yes, root-owned code/unit, reduced OOM preference, memory/CPU limits, read-only system/home mounts and AF_UNIX-only networking. Ordinary users cannot signal its root process or modify installed code; root can override protection. This provides bounded restoration, not immunity from disruption, live-wedge detection or host failure. `cointos stop all` cannot disable a deployed guardian; the updated guardian honors active, bounded maintenance windows issued through the system manager for the selected UID, profile and services. It continues to restore failed units. An older installed snapshot requires an installer update.

Deployment was blocked on desktop sudo authentication; inspect the installed system unit before assuming it is deployed. Evidence: guardian module, installer, systemd unit and `tests/cointos/test_health_guardian.py`. Live restoration qualification must preserve inhabited services.
