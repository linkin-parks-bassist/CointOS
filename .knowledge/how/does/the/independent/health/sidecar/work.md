---
status: green
revised_at: "2026-12-01T09:00:44+11:00"
---

`agent_events/health_sidecar.py` (systemd user unit `cointos-health-sidecar.service`, `MemoryMax=128M`, `CPUQuota=15%`, `Restart=always`) runs independently of `agent-events` and `agent-runtime` (with no `Requires=` or `PartOf=` dependency) so it stays alive when CointOS services wedge or crash.

## Durable stream & mirroring

- Appends every failure alert to its own independent durable JSONL stream at `~/.local/state/cointos-health/events.jsonl`, with per-`(type, target)` cooldowns (default 900s) and KV-cache metric watermarks persisted in `~/.local/state/cointos-health/state.json` (`0600`).
- Best-effort mirrors each alert into CointOS stream `system.health` via `POST /streams` and `POST /events` whenever `127.0.0.1:4222` is reachable.

## Failure detectors

- **Real-time `journalctl -f` watcher (event-driven, 0% idle CPU):** emits `inference.model_reloaded` on Halogen container death/stop/reload or weight re-pinning, and `inference.compaction_storm` on Halogen `PING` silence, `compact_stall`, kernel OOM kills, or `agent-events` RSS watchdog exits.
- **Sparse 30s health probe:**
  - `service.unresponsive`: `agent-events` (`:4222/identities`), `agent-runtime` (`:4212/backends`), or `halogen` (`:8731/health`) unresponsive continuously for `>= 60s`.
  - `memory.high`: `agent-events` RSS `> 900 MiB`, `agent-runtime` RSS `> 1500 MiB`, host swap `>= 80%`, or `MemAvailable < 12 GiB`.
  - `inference.kv_cache_miss`: read-only incremental scan of `agent-runtime/cointel/state.sqlite3` `records WHERE kind='metrics' AND rowid > last_rowid` flagging local turns with `>= 16,384` prompt tokens, `< 50%` cache reuse, and `>= 8,192` uncached tokens.

## Independent Neon diagnostics & Telegram alerts

- On each emitted alert, launches an independent `opencode run --model github-copilot/gemini-4-neon` session in `~/Projects/CointOS` (capped at 1 per `(type, target)` and 2 concurrent overall, logs under `~/.local/state/cointos-health/diag-logs/`) to diagnose, apply safe reversible fixes, and message David on Telegram when warranted.
- Provides `--notify-telegram "<text>"` using `~/.config/agent-ecosystem/cointelamateur.env` (`AGENT_TELEGRAM_BOT_TOKEN`, chat `8898527433`) so diagnostic agents can alert David directly even when `agent-events` is down, without exposing the bot token in prompts.

Evidence: `agent_events/health_sidecar.py`, `systemd/cointos-health-sidecar.service`, `tests/events/test_health_sidecar.py`.
