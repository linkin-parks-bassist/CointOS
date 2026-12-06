---
status: green
revised_at: "2026-12-06T10:05:39+00:00"
---

In Telegram, use Reply on a `[health-sidecar]` message and type your request. Alternatively send `/health your message` to the same bot. The request reaches the health responder, which must deliberately invoke its send command for any acknowledgement or answer to that chat. Ordinary assistant text and hook output remain internal. Older alerts work through their quoted text; saved incident IDs let later replies continue a retained conversation.

[[how/does/the/health/telegram/reply/bridge/work.md]] owns routing, authentication, queue persistence and execution. Its source plugin is `cointos.health_telegram`.

For terminal use, run `health-reply your message`, optionally with `--incident health_ID`; `health-reply --list` lists recorded conversations. The CLI accepts multiple words. Terminal continuation requires a saved diagnostic session; Telegram can start from an older quoted report when none was recorded. Terminal responses appear in the terminal.

Terminal replies resume the saved session using the currently configured diagnostic model, regardless of the model recorded for that incident. They do not use automatic bootstrap fallback. A quota error on this path therefore does not establish that automatic diagnostics or messaging are unavailable: automatic diagnostics can select another routed backend, and notification transport is separate. For a deliberate continuation using an available approved model, set `COINTOS_HEALTH_MODEL=provider/model` on the `health-reply` invocation. A live continuation with `COINTOS_HEALTH_MODEL=openai/gpt-6.1-sol` returned a greeting after the default DeepSeek reply hit its quota. Preserve the incident ID when continuing that conversation.

The host config at `~/.config/cointos/health-sidecar.json` selects `opencode-go/deepseek-v4.1-flash` for diagnostics and escalation. Explicit host preferences can precede the scheduler's discovery snapshot while retaining router policy and access-refused provider exclusion. `opencode models` lists current models without a provider positional argument; Copilot remains work-only.

Evidence: `health_reply.py`, `health_sidecar.py` functions `reply_diagnostic` and `_run_routed_diagnostic`, `health_telegram.py`, their tests, package entry point and installer; live terminal continuation. [[how/does/the/independent/health/sidecar/work.md]] owns automatic diagnostic fallback.
