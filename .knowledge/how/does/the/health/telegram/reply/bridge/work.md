---
status: green
revised_at: "2026-12-04T19:48:23+00:00"
---

`cointos.health_telegram` lets the operator reply to a `[health-sidecar]` Telegram message or send `/health TEXT` to the configured health bot. Its `poll` plugin delegates to the existing Telegram source, preserving its cursor and credentials. Addressed requests get `payload.route=health-sidecar`, so the normal identity subscription requiring `route=bound` does not answer them. Other messages retain ordinary routing.

The host's existing `cointelamateur.telegram` source has `kind=plugin` and `module=cointos.health_telegram`. It retains its ID, stream, credentials and allowlists. Source objects live in `objects(kind='sources')` in the profile's `events.sqlite3`; `cointos.storage` owns transactions. POST /sources is immutable for an existing ID and rejects changed settings. An authorized reconfiguration can use a storage transaction preserving the object and cursor. The source poller rereads current settings on each iteration, allowing this plugin change without restarting CointOS or inference.

The sidecar watcher reads durable source events with a read-only SQLite connection. It verifies stream, source publisher, bot, allowed user and chat. Merged batches are bounded at 100 events. First activation starts at the current high-water mark. Requests are persisted under `telegram-inbox` before advancing `telegram-cursor.json`. The existing source remains the sole Telegram getUpdates poller.

Communication requires a deliberate agent tool call. The worker gives the model a request-bound shell command: `python -m cointos.health_telegram --send-request REQUEST_ID --text MESSAGE`. Only that explicit invocation calls the messenger, using the persisted originating bot/chat and returning its receipt. Acknowledgements, answers, progress and failure notices follow the same rule. Native text, conclusions, hook responses and process completion remain internal; the bridge never derives messages from transcript text. This is David's explicit communication requirement.

A flock-guarded worker runs in independent `cointos-health-chat.scope` with diagnostic resource limits. It runs the configured model in the health directory with `KT_ACTOR=cointos-health`. Known incidents fork retained conversations; older quoted alerts seed fresh conversations with their report and health-tree guidance. Native sessions enter the existing registry.

The single worker drains pending requests in order of their SHA-256 filenames. A long request holds the worker, so a later message can be answered ahead of older queued messages and several explicit replies can arrive as the queue clears. Pending requests become running, then done or failed according to the process exit code. Restarted running requests and legacy answered requests become interrupted without rerunning repairs or sending captured text. Completed requests never rerun. Queue and failure state remain local for inspection. Messenger retries apply only to deliberately submitted messages. Inbound delivery depends on the existing CointOS Telegram source; autonomous probes and outbound alerts retain their independent services.

Evidence: `health_telegram.py`, watcher startup in `health_sidecar.py`, and `tests/cointos/test_health_telegram.py`, covering authorization, source publisher, routing, cursor/replay, older reports, session retention, explicit sends and the absence of sends on transcript output, completion, failure, interruption and legacy captured answers.
