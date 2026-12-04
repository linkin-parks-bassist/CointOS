---
status: green
revised_at: "2026-12-04T06:10:04+00:00"
---

Use `list_backends()` for public model metadata, availability, and exact backend IDs. Pass `station` for another granted spawn station, `provider` to narrow the result or `compaction=false` for a child that requires local inference. The tool checks the caller and target station, including directory restrictions, before requesting provider data.

`list_backends(budget=true)` returns the station, backend rows and provider budget groups. Each provider maps model IDs to reference pricing and groups allowance readings by the exact backend IDs sharing a credential source. Hosted input, cached-input, cache-write and output prices use USD per million tokens when published, with long-context tiers where available. Prices refresh from models.dev in 15-minute windows and may use OpenCode's timestamped cache when the service fails. Registered model IDs come from the scheduler, which refreshes OpenCode discovery at startup and on authenticated `POST /backends/discover`.

The scheduler fetches usage live for each request. Copilot reports provider credits and reset, Go reports remaining fractions of the five-hour, weekly and monthly windows, Personal Console reports workspace spending policies and its Go windows, OpenAI reports account rate-limit windows when its registered OAuth credential permits querying them, and DeepSeek reports cash balance and currency. Local capacity reports aggregate scheduler traffic and headroom. `unknown` means the reading was unavailable or no adapter exists. Empty workspace policies mean the Console published none. Provider snapshots can lag actual usage or reflect a shared account. Reference prices and current usage are inputs to parent judgment; the tool neither reserves capacity nor enforces a spend allowance.

On halomit, the operator confirmed the OpenCode and Codex OpenAI logins share an account. The scheduler's private `openai_codex_usage` config binds the exact OpenCode credential row and database to the Codex auth file and expected OpenAI user and account IDs. The usage adapter reads the current Codex token and verifies the returned identity before publishing windows with source `codex`. Usage reads do not change either login or select credentials for inference.

On the explicit-choice profile, choosing any model at a station with hosted options requires a budget view from the past five minutes and a `model_choice` rationale. A local choice requires a view that included both that local ID and hosted choices. A lookup timeout after 12 seconds reports unknown capacity and still counts as a view. Missing views return an immediate error before admission. Local-only stations require only the selected ID. The rationale records judgment and sets no spending cap.

The scheduler reads its canonical provider credential and sends it only to that provider's configured usage endpoint. MCP results contain sanitized allowance and pricing fields. See `cointos_scheduler/provider_budget.py`, `cointos/spawning.py` and `cointos/service.py`.
