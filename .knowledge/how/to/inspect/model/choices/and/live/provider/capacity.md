---
status: green
revised_at: "2026-12-04T02:29:33+00:00"
---

Use `list_backends()` for public model metadata, availability, and exact backend IDs. Pass `station` for another granted spawn station, `provider` to narrow the result or `compaction=false` for a child that requires local inference. The tool checks the caller and target station, including directory restrictions, before requesting provider data.

`list_backends(budget=true)` returns the station, backend rows and provider budget groups. Each provider maps model IDs to reference pricing and groups allowance readings by the exact backend IDs sharing a credential source. Hosted input, cached-input, cache-write and output prices use USD per million tokens when published, with long-context tiers where available. Prices refresh from models.dev in 15-minute windows and may use OpenCode's timestamped cache when the service fails. Registered model IDs come from the scheduler, which refreshes OpenCode discovery at startup and on authenticated `POST /backends/discover`.

The scheduler fetches usage live for each request. Copilot reports provider credits and reset, Go reports remaining fractions of the five-hour, weekly and monthly windows, Personal Console reports workspace spending policies and its Go windows, OpenAI reports account rate-limit windows when its registered OAuth credential permits querying them, and DeepSeek reports cash balance and currency. Local capacity reports aggregate scheduler traffic and headroom. `unknown` means the reading was unavailable or no adapter exists. Empty workspace policies mean the Console published none. Provider snapshots can lag actual usage or reflect a shared account. Reference prices and current usage are inputs to parent judgment; the tool neither reserves capacity nor enforces a spend allowance.

On halomit, the registered OpenAI connection uses Sign in with ChatGPT token sharing. Its usage request returns HTTP 401 with `no_matching_rule`; displaying models in OpenCode establishes registration, while account capacity stays unknown. The separate local Codex login can read its own usage, and its token has a different subject, so the scheduler cannot attribute those limits to this OpenCode connection. A supported OpenAI OAuth credential with account metadata sends its bound account ID to the usage endpoint.

The scheduler reads its canonical provider credential and sends it only to that provider's configured usage endpoint. MCP results contain sanitized allowance and pricing fields. See `cointos_scheduler/provider_budget.py`, `cointos/spawning.py` and `cointos/service.py`.
