---
status: green
revised_at: "2026-12-08T23:57:31+00:00"
---

`cointos.service_restart_helper` (`systemd/cointos-service-restart-helper.service`) runs as the operator's ordinary user session (no root) and polls operator-configured request directories for JSON restart requests.

Host-specific policy lives in `~/.config/cointos/service-restart-helper.json` (not in the repository): `watch_dirs` lists directories reachable from maintainer stations, `audit_log` sets the JSONL audit path (default `~/.local/state/cointos/service-restart-audit.jsonl`), `poll_seconds` sets the poll interval (default `1.0`), and `allowlist` maps exact `*.service` unit names to allowed requester identities (or `null`/`["*"]` for any named requester). Config is reloaded on each poll.

To request a restart, a maintainer writes a JSON file atomically (write a dotfile temporary and rename to `<id>.json`) in `<watch_dir>/requests/` with `id`, `unit`, `requester`, and optional `reason`. The helper removes the request file, validates unit syntax and allowlist membership (refusing symlinks, malformed JSON, unlisted units, and unauthorized requesters without invoking `systemctl`), executes `systemctl --user restart -- <unit>` when permitted, queries `systemctl --user show` for the new PID and active state, appends a timestamped JSONL audit record, and atomically writes the outcome to `<watch_dir>/results/<id>.json`.

Evidence: `cointos/service_restart_helper.py`, `systemd/cointos-service-restart-helper.service`, `scripts/install`, and `tests/cointos/test_service_restart_helper.py`.
