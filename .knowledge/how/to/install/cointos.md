---
status: green
revised_at: "2026-12-01T17:00:14+11:00"
---

Run `./scripts/install` from `~/Projects/CointOS` to create or update `.venv`, install the editable distribution (providing both `cointos` and the standalone `cointos_scheduler`), link CLI commands into `~/.local/bin` (`cointos`, `cointos-console`, `cointos-trial`, `cointos-service`, `cointos-scheduler`, `cointos-dashboard`, `cointos-private`), install user systemd units into `~/.config/systemd/user/`, and reload systemd.

Pass `--profile NAME --enable --restart` (default profile: `cointel`) to enable `cointos-inference.service`, `cointos-scheduler@NAME.service`, and `cointos@NAME.service` for boot startup under user lingering, restart the scheduler (preserving live workers via `KillMode=process`) and CointOS controllers, and verify `/health` on both. Pass `--restart-inference` only when intentionally reloading the local GPU model.


All installed systemd units explicitly include `%h/.local/bin` and `%h/.opencode/bin` in `PATH` so boot-time lingering starts find `kt` and `opencode` before a desktop login; `cointos/knowledge.py` also falls back to `~/.local/bin/kt` and `~/.knowledge/.tools/kt`.

Use `./scripts/install-profile` to stage a portable bundle into a new independent profile (with optional `--enable`).
