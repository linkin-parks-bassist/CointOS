---
status: green
revised_at: "2026-12-04T07:06:32+00:00"
---

![[how/to/launch/a/cointos/child.md]]


The catalog filters caller, station and directory policy before querying providers. On cointel, `local` is the shared QFN binding. `spawn_reserved_backends` conceals identity-specific bindings such as `local_cointelprofessional` from new agent-tool jobs. The agent catalog exposes only `local` for local inference through the profile’s `spawn_local_backend` setting. Hosted providers are discovered through OpenCode. For `local`, `serving` shows the model IDs reported by the configured loopback `/v1/models` endpoint and the observation time. The `model` field is the configured label. An unavailable probe returns `serving.status: unknown`.

`available: false` means a current temporary exclusion. After its retry window, both `available` fields become unknown and `last_observed_available` preserves the last result.

Budget results include token-price references in USD per million tokens and provider usage grouped by the backend IDs sharing a credential source. Prices come from models.dev with a 15-minute refresh window and a timestamped OpenCode cache fallback. Live allowance covers Copilot credits, OpenCode Go windows, OpenAI rate-limit windows, DeepSeek balances and aggregate local capacity. David confirmed the OpenCode and Codex OpenAI logins share an account. The private `openai_codex_usage` binding pins the OpenCode credential row and expected Codex user and account before publishing Codex usage.

A budget lookup that exceeds 12 seconds reports unknown capacity and counts as a view. Missing views return an immediate admission error. Usage snapshots and prices inform the parent's choice. See `cointos_scheduler/provider_budget.py`, `cointos/spawning.py` and `cointos/service.py`.
