---
status: green
revised_at: "2026-12-01T10:28:24+11:00"
---

`agent_events/health_sidecar.py` (systemd user unit `cointos-health-sidecar.service`, `MemoryMax=128M`, `CPUQuota=15%`, `Restart=always`) and `agent_events/messenger.py` (`cointos-messenger.service`, `MemoryMax=64M`, `CPUQuota=10%`, `Restart=always`) run independently of `agent-events` and `agent-runtime` (with no `Requires=` or `PartOf=` dependency) so monitoring and outbound alerting stay alive when CointOS services wedge or crash.

Both daemons are completely deployment-agnostic: bot env paths, chat IDs, profile names, URLs, and diagnostic model selection live outside the repository in `~/.config/cointos/messenger.json` (`--config` / `COINTOS_MESSENGER_CONFIG`) and `~/.config/cointos/health-sidecar.json` (`COINTOS_HEALTH_CONFIG`), never hardcoded in CointOS source.

## Durable health stream & real-time zero-inference detectors

- Appends every failure alert to `~/.local/state/cointos-health/events.jsonl`, persists per-`(type, target)` cooldowns (default 3600s), global spawn cooldown (default 1800s), and KV-cache metric watermarks in `~/.local/state/cointos-health/state.json` (`0600`), and best-effort mirrors alerts to CointOS stream `system.health`.
- **Three real-time interrupt-driven watchers (0% idle CPU):**
  - `watch_journal`: `journalctl -f` emitting `inference.model_reloaded` on Halogen drops/reloads/weight re-pinning and `inference.compaction_storm` on Halogen `PING` silence, `compact_stall`, kernel OOM kills, or `agent-events` RSS watchdog exits.
  - `watch_memory_psi`: unprivileged Linux PSI `POLLPRI` trigger (`some 500000 2000000`) on `/proc/pressure/memory`, emitting `memory.pressure` immediately on >= 500ms memory stalls in any 2s window.
  - `watch_runtime_sse`: follows `agent-runtime` `/lifecycle/stream` SSE and runs `check_kv_misses_now()` immediately on `request.complete` to catch warm-episode local KV-cache misses in real time.
- **Sparse 60s deterministic probe (zero LLM / zero inference):**
  - `service.unresponsive`: probes `agent-events` (`:4222`), `agent-runtime` (`:4212`), `halogen` (`:8731/health`), and `cointos-messenger` (`:4225/health`), plus an end-to-end zero-inference write+read round-trip on subscriberless `system.health.probe`; emits after `>= 60s` continuous failure.
  - `service.wedged`: checks `/proc/<pid>/stat` for `agent-events`, `agent-runtime`, or `flash_serve` stuck in `D` state for `>= 60s`.
  - `pipeline.delivery_stuck`, `pipeline.request_hanging`, `pipeline.push_broken`: read-only SQLite checks for deliveries stuck in `pending`/`admitting`/`uncertain` `>= 3 min`, runtime requests in `queued`/`running` `>= 15 min`, and `service_status['runtime_push'].ok == false` `>= 2 min`.
  - `memory.high`: `agent-events > 900 MiB`, `agent-runtime > 1500 MiB`, host swap `>= 80%` when `MemAvailable < 32 GiB` or swap `>= 95%`, or `MemAvailable < 12 GiB`.

## Persistent sidecar agent & standalone messenger

- The diagnostic agent owns a persistent private knowledge tree at `~/.local/state/cointos-health/.knowledge/` (initialized by `ensure_knowledge_tree()`, bound as `local:` via `cwd=state_dir`), preserving operational memory across incidents while staying independent of `agent-events`/`agent-runtime`. Only spawns when a problem is detected (max 1 concurrent, 30-min global spawn cooldown, isolated in a `systemd-run --user --scope` with `MemoryHigh=3G`/`MemoryMax=4G`). Notification policy defaults to **silent** (catastrophic/unrecoverable failures only).
- `cointos-messenger.service` listens on `http://127.0.0.1:4225` (`GET /health`, bearer-authenticated `POST /send` accepting optional `sender` prefix, idempotency-key dedup, 10s exact-duplicate window, and durable JSONL retry spool). In `agent_events/telegram.py`, messages sent to `user` by ephemera or other agents carry `from_name` and are prefixed `[<name>]` so operators know who sent them and can tell the bot to reply by name via `send_message`.

## `cointos` CLI controls

`agent_events/trial.py` (`~/.local/bin/cointos`) provides `cointos health`, `cointos start/stop/restart/enable [events|runtime|inference|messenger|sidecar|all|<unit>.service]` (auto-reloading units and falling back to `SUDO_ASKPASS="$HOME/.local/bin/sudo-askpass" sudo -A systemctl --machine=<user>@.host --user` when no user D-Bus session is present), `cointos notify "<text>" [--from <sender>]`, `cointos dashboard`, and `cointos logs [target]`.

Evidence: `agent_events/health_sidecar.py`, `agent_events/messenger.py`, `agent_events/telegram.py`, `agent_events/trial.py`, `systemd/cointos-health-sidecar.service`, `systemd/cointos-messenger.service`, `tests/events/test_health_sidecar.py`, `tests/events/test_messenger_and_cli.py`.
