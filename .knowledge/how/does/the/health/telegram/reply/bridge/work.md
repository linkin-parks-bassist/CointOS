---
status: green
revised_at: "2026-12-06T10:06:49+00:00"
---

Reply to a `[health-sidecar]` Telegram message or send `/health TEXT` to the configured bot. The `cointos.health_telegram` poll plugin reuses the sole Telegram source, cursor and credentials, and marks addressed events `route=health-sidecar` so the ordinary identity subscription does not answer them.

The `cointelamateur.telegram` source retains its ID, stream, credentials and allowlists. Source settings live in `objects(kind='sources')` in the event store. The watcher accepts only the configured stream, source publisher, bot, user and chat. It persists bounded batches under `telegram-inbox` before advancing `telegram-cursor.json`. See [[how/to/reply/to/a/health/sidecar/diagnostic.md]] for operator commands.

The worker uses its own authenticated loopback OpenCode server inside `cointos-health-chat.scope`. It runs the configured model in the health directory with `KT_ACTOR=cointos-health` and registers native sessions for continuation. A known incident forks its retained session. An older quoted alert can seed a fresh incident. Keeping this server independent lets it repair CointOS even if the controller or scheduler is down.

The Telegram worker launches `health.DEFAULT_DIAG_MODEL` directly; it does not use the automatic diagnostic runner's routed bootstrap fallback. If that provider hits quota, the request can reach the inbox and still fail before a responder can send an acknowledgement. `finish` records a nonzero exit as `failed`; the drain loop selects only `pending` requests, so failed requests are not automatically retried. The live inbox contains three recent failed requests with exit code 1, and `telegram-chat.log` records three OpenCode Go quota errors. Automatic diagnostics can continue through another routed backend while Telegram conversations fail. Diagnose this from inbox status and the chat log before attributing silence to incoming-message routing.

The idle worker selects the oldest pending request by its recorded arrival time. After the initial prompt is admitted, compatible follow-ups go into the running OpenCode session through the same native `delivery: steer` operation used by managed agents. An unquoted follow-up joins the current request in that bot/chat; a quoted follow-up must match the active incident or quote. Other conversations stay queued. Native message IDs are deterministic for retries. Completed requests do not rerun; interrupted operations and legacy captured answers stay local.

Telegram sends still require a deliberate agent tool call, `python -m cointos.health_telegram --send-request REQUEST_ID --text MESSAGE`, bound to that request’s bot and chat. The responder acknowledges longer work early and sends progress when the operator needs it. Native text, conclusion, hooks and process completion never send automatically.

Evidence: `health_telegram.py`, watcher startup in `health_sidecar.py`, the shared OpenCode wire helpers in `cointos_scheduler/client.py`, and `tests/cointos/test_health_telegram.py`. The generated OpenCode smoke used a loopback provider and showed a follow-up entering the same live session during an active first request.
