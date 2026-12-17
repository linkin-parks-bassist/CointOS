---
status: green
revised_at: "2026-12-17T06:13:18+00:00"
---

Call `get_provider_usage({"provider":"openai"})` for current OpenAI allowance. Omit `provider` for the station overview. Each `usage` row identifies the provider and reports available measurements such as the window length, percentage remaining, reset time and observation time. Separate credentials have separate readings scoped by backend ID. Unknown rows give a reason. `list_backends({"budget":true})` returns the same summary first and places the applicable readings on each model row.

![[how/to/launch/a/cointos/child.md]]

The catalog reads the caller's single canonical backend policy and applies execution-directory rules before querying providers. Station provider defaults initialize new agents once; stale station bindings and event labels cannot narrow an existing grant. [[how/does/the/agent/backend/policy/authority/work.md]] owns updates and migration. On cointel, `local` is the shared QFN binding. `spawn_reserved_backends` conceals identity-specific bindings such as `local_cointelprofessional` from new agent-tool jobs. The agent catalog exposes only `local` for local inference through the profile’s `spawn_local_backend` setting. Hosted providers are discovered through OpenCode. For `local`, `serving` shows the model IDs reported by the configured loopback `/v1/models` endpoint and the observation time. The `model` field is the configured label. An unavailable probe returns `serving.status: unknown`.

When several local candidates remain, `list_backends` also applies `cointos_router` resource visibility from live scheduler telemetry: a resident large local model suppresses competing local backends such as discovered `Lemonade/*`, and `source: configured` catalog entries do not count as resident weights.

`available: false` means a current temporary exclusion. After its retry window, both `available` fields become unknown and `last_observed_available` preserves the last result.

Budget results include token-price references in USD per million tokens and provider usage grouped by the backend IDs sharing a credential source. Prices come from models.dev with a 15-minute refresh window and a timestamped OpenCode cache fallback. Live allowance covers Copilot credits, OpenCode Go windows, OpenAI rate-limit windows and aggregate local capacity. David confirmed the OpenCode and Codex OpenAI logins share an account. The private `openai_codex_usage` binding pins the OpenCode credential row and expected Codex user and account before publishing Codex usage.

A budget lookup that exceeds 12 seconds reports unknown capacity. Usage snapshots and prices inform the parent’s choice. Spawn admission checks the backend and station grants. See `cointos_scheduler/provider_budget.py`, `cointos/spawning.py`, `cointos/telemetry.py` and `cointos/service.py`; `tests/cointos/test_list_backends.py` covers privilege policy, station scoping and resource suppression.
