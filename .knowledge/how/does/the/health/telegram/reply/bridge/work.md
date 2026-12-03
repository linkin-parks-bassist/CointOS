---
status: green
revised_at: "2026-12-03T09:00:51+00:00"
---

`cointos.health_telegram` lets the operator reply to a `[health-sidecar]` Telegram message or send `/health TEXT` to the configured health bot. Its `poll` plugin delegates to the existing Telegram source, preserving its cursor and credentials. Addressed requests get `payload.route=health-sidecar`, so the normal identity subscription requiring `route=bound` does not answer them. Other messages retain ordinary routing.

The host's existing `cointelamateur.telegram` source has `kind=plugin` and `module=cointos.health_telegram`. It retains its ID, stream, credentials and allowlists. Source objects live in `objects(kind='sources')` in the profile's `events.sqlite3`; `cointos.storage` owns transactions. POST /sources is immutable for an existing ID and rejects changed settings. An authorized reconfiguration can use a storage transaction preserving the object and cursor. The source poller rereads current settings on each iteration, allowing this plugin change without restarting CointOS or inference.

The sidecar watcher reads durable source events with a read-only SQLite connection. It verifies stream, source publisher, bot, allowed user and chat. Merged batches are bounded at 100 events. First activation starts at the current high-water mark. Requests are persisted under `telegram-inbox` before advancing `telegram-cursor.json`. The existing source remains the sole Telegram getUpdates poller.

A flock-guarded worker runs in independent `cointos-health-chat.scope` with diagnostic memory, swap and runtime limits. It acknowledges requests, runs the configured model in the health directory with `KT_ACTOR=cointos-health`, and sends response text through the messenger to the originating bot/chat. Text parts are combined so later maintenance-hook output cannot replace the answer. Known incidents fork retained native conversations to avoid disturbing active diagnostics; older quoted alerts seed fresh conversations with their report and health-tree guidance. Responses include an incident ID and native sessions enter the existing registry.

Pending, running, answered and done states survive restarts. Completed requests never rerun. An interrupted running request produces an interruption response rather than replaying potentially completed repairs. Answered requests retry delivery without inference replay; messenger spooling retains transport retries. Inbound delivery depends on the existing CointOS Telegram source; autonomous probes and outbound alerts retain their independent services.

Evidence: `health_telegram.py`, watcher startup in `health_sidecar.py`, and `tests/cointos/test_health_telegram.py`, covering authorization, source publisher, routing, cursor/replay, older reports, session retention and delivery.
