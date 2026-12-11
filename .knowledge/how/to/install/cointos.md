---
status: green
revised_at: "2026-12-11T07:14:55+00:00"
---

Run `./scripts/install` from `~/Projects/CointOS` to create or update `.venv`, install the editable distribution (providing both `cointos` and the standalone `cointos_scheduler`), link CLI commands into `~/.local/bin` (`cointos`, `cointos-console`, `cointos-trial`, `cointos-service`, `cointos-scheduler`, `cointos-dashboard`, `cointos-private`), install user systemd units into `~/.config/systemd/user/`, and reload systemd.

Before any controller restart, coordinate with active code editors and deploy a complete, tested, committed source revision. The installed distribution is editable: a process restart imports the working tree, including unfinished edits. A scheduler restart also restarts the dependent CointOS controller through its `PartOf=` relationship. Treat that operation as a deployment of both packages; agreement from the scheduler repair owner alone does not establish that concurrent CointOS edits are ready. Unrelated dirty files do not prevent deployment, but unfinished changes in modules the restarted processes import must be completed or isolated without discarding user work.

For an isolated, committed `cointos.health_sidecar` change with no shared dependency changes, inspect `systemctl --user cat cointos-health-sidecar.service` and its editable import path, then restart only `cointos-health-sidecar.service`. Do not run the full installer or restart scheduler, CointOS controller or inference for that deployment. Verify the new sidecar PID/start time, watcher thread and bounded journal for startup errors; durable alert attachment remains unqualified until a natural qualifying event. The attribution contract is [[how/does/the/health/sidecar/preserve/bounded/memory/pressure/attribution/evidence.md]].

Pass `--profile NAME --enable --restart` (default profile: `cointel`) to enable `cointos-inference.service`, `cointos-scheduler@NAME.service`, and `cointos@NAME.service` for boot startup under user lingering, restart the scheduler (preserving live workers via `KillMode=process`) and CointOS controllers, and verify `/health` on both. Pass `--restart-inference` only when intentionally reloading the local GPU model; never stop inference for diagnostics.

Every scheduler or inference restart interrupts in-flight native model streams. Instances call the scheduler's `http://127.0.0.1:4212/v1` proxy, not the engine, so opencode retries (`ECONNRESET`, then `ECONNREFUSED`) and the worker watchdog can raise several `inference.stalled/no_native_progress` alerts for minutes; an inference-only restart instead fails the scheduler's own engine call and can raise `inference.failure`. Both `cointos restart` and `./scripts/install --restart` declare a bounded maintenance window for the units they restart and close it after health recovers. A bare `systemctl --user stop/restart` remains uncovered: wrap it in `cointos maintenance begin scheduler cointos inference --seconds N --reason "deploy: ..."`, then verify every affected owner resumes with a completed turn.

After deployment, inspect durable `service_status` errors and verify new lifecycle facts advance the push cursor. An HTTP health response or a caught-up cursor with no new work does not establish delivery or model progress. Verify affected inference through advancing generated/prefill counters across samples or a new completed turn, using only authorized data.

All installed systemd units explicitly include `%h/.local/bin` and `%h/.opencode/bin` in `PATH` so boot-time lingering starts find `kt` and `opencode` before a desktop login; `cointos/knowledge.py` also falls back to `~/.local/bin/kt` and `~/.knowledge/.tools/kt`.

Use `./scripts/install-profile` to stage a portable bundle into a new independent profile (with optional `--enable`).
