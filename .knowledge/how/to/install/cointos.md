---
status: green
revised_at: "2026-11-29T21:49:09+11:00"
---

Run `./scripts/install` from `~/Projects/CointOS` to create or update `.venv`, install the editable `cointos` package (providing both `agent_runtime` and `agent_events`), link CLI commands into `~/.local/bin` (`cointos`, `agent-console`, `agent-trial`, `agent-runtime`, `agent-events`, `agent-dashboard`, `agent-private`), install user systemd units into `~/.config/systemd/user/`, and reload systemd.

Pass `--profile NAME --enable --restart` (default profile: `cointel`) to enable `agent-inference.service`, `agent-runtime@NAME.service`, and `agent-events@NAME.service` for boot startup under user lingering, restart the runtime (preserving live workers via `KillMode=process`) and events controllers, and verify `/health` on both. Pass `--restart-inference` only when intentionally reloading the local GPU model.

All installed systemd units explicitly include `%h/.local/bin` and `%h/.opencode/bin` in `PATH` so boot-time lingering starts find `kt` and `opencode` before a desktop login; `agent_events/knowledge.py` also falls back to `~/.local/bin/kt` and `~/.knowledge/.tools/kt`.

Use `./scripts/install-profile` to stage a portable bundle into a new independent profile (with optional `--enable`).
