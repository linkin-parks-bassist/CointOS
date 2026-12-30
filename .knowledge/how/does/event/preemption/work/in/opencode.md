---
status: green
revised_at: "2026-12-30T21:20:00+00:00"
---

Every CointOS stream pre-empts interactive OpenCode by default, including direct messages, job lifecycle events and transcription. Set `preempt: false` on an individual stream for ordinary steering before the next model call. Either setting starts an idle session. This is independent of managed delivery modes, Codex steering and burst formatting.

The stream record owns the flag. The controller reads it alongside `burst_seconds` and `truncate` for each OpenCode brief batch. A change applies on the next read without reconnecting. The inbox plugin removes delivery metadata before archiving. Within one SSE read, any newly claimed enabled event triggers one pre-emption with all new events in wire order. The prompt ID derives from the session and last enabled event. A replayed event cannot trigger a second interruption.

OpenCode 2.4.5's session runner owns execution. Idle sessions start normally. For active sessions the plugin admits the event prompt with steer and resume before requesting `POST /api/session/:sessionID/background` (Ctrl+B). The server releases blocking jobs such as shell commands and full Code Mode scripts so their results can arrive later. The request can succeed without moving anything. If the the event prompt ID still appears in the native inbox, the plugin calls `session.interrupt` with resume enabled to interrupt generation or a remaining blocking tool. Interruption cannot undo prior effects. The inbox observation and interrupt are separate operations.

The plugin SDK lacks backgrounding. On Linux the plugin matches its own listening socket to a unique IPv4 loopback port and authenticates locally using its own launch environment because standalone clears the password from process.env. A different server cannot control these jobs. If discovery or the active check fails, it logs a warning and interrupts before submitting the event prompt. Background or inbox lookup failure falls back to interrupt with resume after admission.

Run `python -m pytest -m slow tests/cointos/test_opencode_preemption.py` with the project environment. The suite exercises the actual private server against generated SSE and provider traffic, including opted-out events followed by default-on events during blocked generation, MCP, shell completion after correction, and idle delivery. Node fixtures cover mixed batches and fallback.
