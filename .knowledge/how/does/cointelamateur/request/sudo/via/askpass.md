---
status: green
revised_at: "2026-12-30T11:01:50+00:00"
---

`~/.local/bin/cointos-sudo` uses `systemd-run --user` to invoke `cointos/sudo_host.py` in the host user session.

- **Primary path (desktop/TUI):** When a graphical session (`DISPLAY` or `WAYLAND_DISPLAY`) and `~/.local/bin/sudo-askpass` are present, `cointos-sudo COMMAND [ARG ...]` (with optional `--reason`) runs `sudo -A` with the local desktop askpass dialog directly — no Telegram card and no chat-log noise. Pass `--desktop` / `--local` to require desktop askpass explicitly.
- **Opt-in remote path (Hub/dashboard):** Pass `~/.local/bin/cointos-sudo --remote --reason "why root is needed" COMMAND [ARG ...]` (or set `COINTOS_SUDO_REMOTE=1`) when David is away from the desktop or working over Telegram. If no desktop session is available, `cointos-sudo` falls back to remote approval when `--reason` is provided. Pass `--agent NAME` (or `COINTOS_AGENT_ID`) to identify the requester; never put secrets in argv or cwd.

Remote approval requires one-time enrollment via `~/.local/bin/cointos-sudo --enroll` in a trusted interactive terminal with the default GNOME keyring unlocked (`--status` checks, `--forget` removes). An authenticated `POST /sudo/request` waits up to five minutes on `cointos/sudo_auth.py` `Approvals`, the controller's single in-memory authority shared by the signed-in dashboard Authenticate dialog and paired Android Hub. The controller posts a generic alert to the cointelamateur Hub mailbox without command details. The review surfaces share a UTC decision receipt so duplicate taps, lost acknowledgements, and competing decisions cannot grant a second execution. Normal command I/O and exit status pass through.

`tests/cointos/test_sudo*.py` covers host dispatch, desktop-primary vs opt-in `--remote` routing, Hub alerts without Telegram, dashboard decisions, and fail-closed transitions.
