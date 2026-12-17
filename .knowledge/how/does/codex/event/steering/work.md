---
status: green
revised_at: "2026-12-17T22:40:40+00:00"
---

Codex event delivery uses native `turn/steer` as soon as an addressed CointOS SSE event arrives. It never calls Codex's conversation queue or starts a replacement turn. Steered event text (`cointos/codex_inbox.py:event_text`) uses the shared [[how/does/event/history/enter/agent/context.md]] display, including the sequence, occurrence timestamp, publisher and readable body. [[how/should/voice/dictation/reach/agents.md]] covers focused terminal registration.

`cointos/codex_steer.py` connects by WebSocket over the existing Unix control socket under `$CODEX_HOME/app-server-control/app-server-control.sock` (default `~/.codex`). It initializes the protocol, reads thread metadata and one metadata-only latest turn, then sends `turn/steer` with the required active `expectedTurnId`. A deterministic UUID derived from the event ID is supplied as `clientUserMessageId`. An acknowledgement must name the expected turn. Raw JSON lines through `codex app-server proxy` are not this socket's framing.

`cointos/codex_inbox.py` follows the filtered recipient inbox. Its cursor advances only after native steering acceptance. The delivery receipt records event ID, thread, turn, mode and time under the existing per-thread `cointos-relay` state directory. Failed delivery retains the cursor and retries the durable source; it does not fall back to a queued prompt or the legacy mailbox writer. A crash between acceptance and cursor persistence can replay an attempt, so acceptance and model receipt remain distinct.

An idle thread has no active turn to steer. It retains its event for a later active turn and reports retrying status; this transport does not silently start or resume it. Keep an authorized autonomous turn active when continuous steering is required. Healthy inboxes use SSE, with backoff only after errors.

`tests/cointos/test_codex_steer.py` exercises actual Unix WebSocket transport against a local fixture: active-turn preconditions, stable input IDs, unrelated notifications, idle refusal, turn races and acknowledgement mismatch. Inbox tests check acceptance-before-cursor and failure without queue/mailbox fallback. Eleven focused Codex tests pass with ResourceWarnings treated as errors.

Live qualification used a separate Codex test thread: native steering was accepted during a running shell command and the model acknowledged the marker. A second end-to-end check sent a real addressed CointOS event through SSE and this relay; its delivery receipt and model acknowledgement matched, with zero queued submissions. The active AoE production relay also accepted a real worker report into its already-running turn, with matching event/turn receipt and visible model consumption. It runs as the user unit `cointos-codex-steer-aoe`; only the old standalone relay was replaced. The obsolete queue helper remains stopped. This establishes active-turn delivery, not guaranteed interruption of an already running tool or automatic MCP reconnection/binding. Existing MCP processes retain loaded code; new processes use this implementation. [[how/do/codex/sessions/integrate/with/cointos.md]] owns identity binding.
