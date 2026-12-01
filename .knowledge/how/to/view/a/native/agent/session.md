---
status: green
revised_at: "2026-11-26T07:31:52+11:00"
---

Use cointos-scheduler attach INSTANCE --root STATE_ROOT to open the existing OpenCode session in the current terminal. The command authenticates against the root's configured controller, reads the selected instance, refuses stopped/deleted/failed executions, and validates its exact native session before launching the client. A paused running server can be viewed without resuming work.

viewer.py reuses worker.environment and the standard executable. It keeps private XDG/config/model paths, passes OPENCODE_PASSWORD in environment rather than arguments, sets the station cwd and invokes OpenCode with --server URL --session SESSION. This version has no separate attach subcommand. The helper never launches a new server, creates a session or submits a prompt.

The native TUI displays the authoritative conversation and tool activity and allows interactive input into that same session. Closing the client leaves the worker and controller alive. If a worker replacement changes its native server address, reopen the viewer. Runtime pause and stop remain separate commands; the UI is not a substitute for durable request/lifecycle receipts.

For the supervised trial, cointos-trial tui --popup resolves the persistent identity and opens this client in GNOME Terminal; cointos-trial monitor --popup shows separate event/request/reply state. The sibling how/to/view/the/trial.md owns those upper-layer commands.

Evidence: live desktop inspection showed the retained watcher transcript and unchanged session/worker. tests/test_runtime.py's native OpenCode case starts a real PTY client against its disposable server, verifies retained assistant output, closes the client and checks that the worker survives without another provider request.
