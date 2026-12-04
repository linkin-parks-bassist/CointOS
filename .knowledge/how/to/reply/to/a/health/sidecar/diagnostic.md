---
status: green
revised_at: "2026-12-04T06:53:14+00:00"
---

In Telegram, use Reply on a `[health-sidecar]` message and type your request. Alternatively send `/health your message` to the same bot. The request reaches the health responder, which must deliberately invoke its send command for any acknowledgement or answer to that chat. Ordinary assistant text and hook output remain internal. Older alerts work through their quoted text; saved incident IDs let later replies continue a retained conversation.

[[how/does/the/health/telegram/reply/bridge/work.md]] owns routing, authentication, queue persistence and execution. Its source plugin is `cointos.health_telegram`.

For terminal use, run `health-reply your message`, optionally with `--incident health_ID`; `health-reply --list` lists recorded conversations. The CLI accepts multiple words. Terminal continuation requires a saved diagnostic session; Telegram can start from an older quoted report when none was recorded. Terminal responses appear in the terminal.

The host config at `~/.config/cointos/health-sidecar.json` selects `opencode-go/deepseek-v4.1-flash` for diagnostics and escalation. Explicit host preferences can precede the scheduler's discovery snapshot while retaining router policy and access-refused provider exclusion. `opencode models` lists current models without a provider positional argument; Copilot remains work-only.

Evidence: `health_reply.py`, `health_telegram.py`, `health_sidecar.py`, their tests, package entry point and installer. Live terminal continuation has verified retained Neon context.
