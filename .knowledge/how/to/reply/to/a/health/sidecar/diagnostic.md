---
status: green
revised_at: "2026-12-03T08:51:25+00:00"
---

Run `health-reply "your message"` in a terminal to resume the most recent recorded diagnostic conversation. Use `health-reply --list` to list incidents, then `health-reply --incident health_ID "your message"` to select one. Responses appear in the terminal. This command uses the current configured diagnostic model and the health working directory with `KT_ACTOR=cointos-health`, retaining the original OpenCode conversation. It refuses a conversation whose diagnostic lock is still held. Telegram alerts remain outbound; this command supplies the reply path.

`run_diagnostic` records native `sessionID` values under `~/.local/state/cointos-health/sessions/`, with incident, model, summary and lock identity. New diagnostic prompts require the incident ID in reports. Conversations created before session recording are not automatically listed. `cointos.health_reply` owns the CLI; the package entry point and installer expose `health-reply`.

The host config at `~/.config/cointos/health-sidecar.json` selects `opencode/gemini-4-neon` for both diagnostics and escalation. `diagnostic_candidates` admits an explicitly configured preference ahead of a stale discovery snapshot while retaining router policy and access-refused provider exclusion. OpenCode V2 lists all models with `opencode models`; it rejects a provider positional argument. Neon is available through OpenCode's own provider, while Copilot remains work-only.

Evidence: `cointos/health_reply.py`, `cointos/health_sidecar.py`, `pyproject.toml`, `scripts/install`, and session retention/routing tests in `tests/cointos/test_health_sidecar.py`. A live Neon follow-up returned the token supplied in its initial conversation, verifying retained-context replies.
