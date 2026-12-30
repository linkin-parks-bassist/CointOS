---
status: green
revised_at: "2026-12-30T21:11:16+00:00"
---

Finalized speech should pre-empt interactive OpenCode work while preserving eligible running tools. In `cointos/opencode_inbox_plugin.mjs`, a newly claimed `words` event on `voice.*` triggers one pre-emption for its SSE batch. The prompt ID derives from the session and last speech event. Other batches retain ordinary steering, which waits for the next model call.

OpenCode 2.4.5's session runner owns execution. Idle sessions start normally. For active sessions the plugin admits speech with steer and resume before requesting `POST /api/session/:sessionID/background` (Ctrl+B). The server releases blocking jobs such as shell commands and full Code Mode scripts so their results can arrive later. The request can succeed without moving anything. If the speech ID still appears in the native inbox, the plugin calls `session.interrupt` with resume enabled to interrupt generation or a remaining blocking tool. Interruption cannot undo prior effects. The inbox observation and interrupt are separate operations.

The plugin SDK lacks backgrounding. On Linux the plugin matches its own listening socket to a unique IPv4 loopback port and authenticates locally using its own launch environment because standalone clears the password from process.env. A different server cannot control these jobs. If discovery or the active check fails, it logs a warning and interrupts before submitting speech. Background or inbox lookup failure falls back to interrupt with resume after admission.

Run `python -m pytest -m slow tests/cointos/test_opencode_voice.py` with the project environment. The suite exercises the actual private server against generated SSE and provider traffic, including blocked generation, MCP, shell completion after correction, and idle delivery. Node fixtures cover mixed batches and fallback.
