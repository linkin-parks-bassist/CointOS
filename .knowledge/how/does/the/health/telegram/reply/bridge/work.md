---
status: green
revised_at: "2026-12-03T08:58:17+00:00"
---

`cointos.health_telegram` lets the operator reply to a `[health-sidecar]` Telegram message or send `/health TEXT` to the configured health bot. Its `poll` plugin delegates to the existing Telegram source, preserving that source's cursor and credential bindings. Addressed requests get `payload.route=health-sidecar`, so the normal identity subscription requiring `route=bound` does not answer them. Other messages keep their ordinary route. Configure the health bot's existing source with `kind=plugin` and `module=cointos.health_telegram`; keep its original ID, stream, credentials and allowlists.

The sidecar's watcher reads that source's durable events from `events.sqlite3` through a read-only connection, checking stream, source publisher, bot, allowed user and allowed chat. Batches are limited to 100 events per source. First activation starts at the current high-water mark. Addressed requests are persisted under `telegram-inbox` before advancing `telegram-cursor.json`. The source continues to own Telegram getUpdates; the bridge never opens another Telegram poller.

A single flock-guarded worker runs in the independent `cointos-health-chat.scope` with diagnostic memory, swap and runtime limits. It acknowledges requests, invokes the configured health model in the health directory with `KT_ACTOR=cointos-health`, and returns final text through the messenger to the originating bot/chat. A known incident forks its retained native conversation to avoid interfering with an active diagnostic; older quoted alerts seed a fresh conversation with the quoted report and health-tree guidance. Responses include an incident ID, allowing later replies to follow that conversation. Native session IDs are retained in the existing session registry.

Pending, running, answered and done request states survive restarts. Completed requests never rerun. An interrupted running request produces a visible interruption response rather than replaying potentially completed repairs. An answered request retries delivery without rerunning inference; messenger spooling retains outbound transport retries. Inbound delivery requires the existing CointOS Telegram source; autonomous health probes and outbound alerts retain their independent services.

Evidence: `cointos/health_telegram.py`, the watcher startup in `health_sidecar.py`, and `tests/cointos/test_health_telegram.py`, covering authorization, publisher validation, routing, durable cursor/replay, older-alert context, session retention and delivery.
