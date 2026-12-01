---
status: green
revised_at: "2026-11-26T09:44:02+11:00"
---

The old supervised watcher trial is stopped, with its state retained and no boot autostart. Its scheduler/CointOS services used ports 4210/4220, separate trial state roots and a disposable *.txt workspace. Its backend still names the retired CointOS gateway on 4200; do not start that old profile or revive CointOS for it. The obsolete bootstrap has been removed from trial.py; no default command regenerates it.

Current managed deployment is the cointel profile described by how/to/migrate/cointel/amateur.md. cointos-trial and cointos-console now default to cointel; --profile selects an existing installation. Supply the actual --identity or --job for visibility/identity controls. Starting controllers leaves explicit agent stop/pause holds intact. The old trial profile is historical, not a production fallback. how/to/view/the/trial.md describes retained native viewing mechanisms.

The former bootstrap created trial-desk/watcher, established a filesystem baseline and published local reports on user.messages. Current start only starts the configured profile's services. It has no Telegram/private-professional station or recurring model job. stop halts event polling, explicitly stops trial executions and stops their controller, preserving files, pending evidence, receipts and native sessions. Controller-only restart ordinarily leaves workers alive. Generated test_profile_start.py verifies startup issues no inhabitant controls; viewer tests cover unchanged popup behavior.

Earlier assisted generated-content qualification established file-create/edit marker reports, paused input surviving controller replacement, native-session preservation and explicit stop/start recovery without duplicate reports. Its evidence remains ~/.local/state/cointos/trial/acceptance.json and retained CointOS/scheduler receipts. Those short legacy results do not qualify the independent profile's sustained uptime, hosted providers, semantic judgment or native GPU preemption/cache performance.
