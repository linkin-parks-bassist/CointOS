---
status: green
revised_at: "2026-12-04T06:23:31+00:00"
---

On a station with hosted options, call `list_backends` with the first argument object, then `spawn_ephemeral` with the second within five minutes. Omit `station` from both to use your current station.

```json
{"station":"cointelprofessional","budget":true}
```

```json
{"station":"cointelprofessional","backend":"github-copilot/mai-code-2-flash","title":"Index verified findings","text":"Index the supplied verified findings and report the updated leaves.","model_choice":"This is sustained filing. The model supports tool use and the current Copilot allowance covers one pass."}
```

Pick an exact backend ID from the returned `backends` array and explain the real task, capability and budget tradeoff. A local choice on a mixed station requires the view to include that local ID and hosted alternatives. At a local-only station, send `text`, `backend` and a useful `title`. The tool has no `routing` argument. Use `id` to retry an identical request. `list_backends` also accepts `provider` and `compaction`.

The catalog filters caller, station and directory policy before querying providers. On cointel, `local` is the shared QFN binding. `spawn_reserved_backends` conceals identity-specific bindings such as `local_cointelprofessional` from new agent-tool jobs. Local models are explicitly configured and hosted providers are discovered through OpenCode.

Budget results include token-price references in USD per million tokens and provider usage grouped by the backend IDs sharing a credential source. Prices come from models.dev with a 15-minute refresh window and a timestamped OpenCode cache fallback. Live allowance covers Copilot credits, OpenCode Go windows, OpenCode Personal workspace policies and Go windows, OpenAI rate-limit windows, DeepSeek balances and aggregate local capacity. David confirmed the OpenCode and Codex OpenAI logins share an account. The private `openai_codex_usage` binding pins the OpenCode credential row and expected Codex user and account before publishing Codex usage.

A budget lookup that exceeds 12 seconds reports unknown capacity and counts as a view. Missing views return an immediate admission error. Usage snapshots and prices inform the parent's choice, and `model_choice` sets no spending cap. See `cointos_scheduler/provider_budget.py`, `cointos/spawning.py` and `cointos/service.py`.
