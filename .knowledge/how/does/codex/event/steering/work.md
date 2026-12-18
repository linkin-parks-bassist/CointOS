---
status: green
revised_at: "2026-12-18T02:28:08+00:00"
---

Codex treats focused speech as user input. The first batch on a loaded idle thread, including a fresh TUI with no messages, starts a native `turn/start`. An active thread receives `turn/steer` with its required `expectedTurnId`. Only system-published `words` with a recording ID on the exact recipient's [[how/should/voice/dictation/reach/agents.md]] stream can start a turn. Ordinary events wait for an active turn. No delivery uses the conversation queue. The input uses [[how/does/event/history/enter/agent/context.md]] with occurrence time and flags.

`cointos/codex_steer.py` connects by WebSocket over `$CODEX_HOME/app-server-control/app-server-control.sock` (default under `~/.codex`). It reads thread metadata, checks the latest turn metadata when active, and supplies a stable UUID derived from the event ID as `clientUserMessageId`. Start requires a returned turn ID and steer requires a matching acknowledgement. A failed steer, an unloaded thread or a system error never triggers a fallback start.

`cointos/codex_inbox.py` follows the filtered SSE inbox and records native acceptance in the thread's `cointos-relay` directory. When idle observations precede speech, it checkpoints the accepted voice sequence separately and reconnects to deliver the gap without repeating that batch. Only contiguous acceptance advances the main cursor. A crash before checkpoint persistence can replay an attempt. Native acceptance and model consumption remain distinct.

`tests/cointos/test_codex_steer.py` exercises the Unix WebSocket protocol and `test_codex_inbox.py` checks cursor replay. A fresh isolated Codex TUI displayed a five-word synthetic batch from a CointOS test subscription with a native start receipt. The test used a fixture provider and simulated focus.

Live qualification used a separate Codex test thread: native steering was accepted during a running shell command and the model acknowledged the marker. A second end-to-end check sent a real addressed CointOS event through SSE and this relay; its delivery receipt and model acknowledgement matched, with zero queued submissions. The active AoE production relay also accepted a real worker report into its already-running turn, with matching event/turn receipt and visible model consumption. It runs as the user unit `cointos-codex-steer-aoe`; only the old standalone relay was replaced. The obsolete queue helper remains stopped. This establishes active-turn delivery, not guaranteed interruption of an already running tool or automatic MCP reconnection/binding. Existing MCP processes retain loaded code; new processes use this implementation. [[how/do/codex/sessions/integrate/with/cointos.md]] owns identity binding.
