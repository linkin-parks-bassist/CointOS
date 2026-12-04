---
status: green
revised_at: "2026-12-04T06:29:16+00:00"
---

On a station with hosted options, call `list_backends` with the first argument object, then `spawn_ephemeral` with the second within five minutes. Omit `station` from both to use your current station.

```json
{"station":"cointelprofessional","budget":true}
```

```json
{"station":"cointelprofessional","backend":"github-copilot/mai-code-2-flash","title":"Index verified findings","text":"Index the supplied verified findings and report the updated leaves.","model_choice":"This is sustained filing. The model supports tool use and the current Copilot allowance covers one pass."}
```

Pick an exact backend ID from the returned `backends` array and explain the real task, capability and budget tradeoff. A local choice on a mixed station requires the view to include that local ID and hosted alternatives. At a local-only station, send `text`, `backend` and a useful `title`. The tool has no `routing` argument. Use `id` to retry an identical request. `list_backends` also accepts `provider` and `compaction`.

For local inference use `backend="local"`. David controls local model selection, loading and unloading. Discovery supplies hosted choices only.

Start with an established choice for the task. On Work, use Copilot MAI Code 2 Flash for economical filing or ingestion and Copilot Sonnet 5.5 for demanding engineering. Reserve Gemini 4 Neon for jobs that justify a flagship. Outside Work, consider OpenCode Go DeepSeek Flash for routine hosted work and OpenAI Sol for demanding engineering, subject to the target station's catalog and live capacity. OpenCode Personal is a last resort. On cointel, Haiku 4.5 is excluded from new agent spawns.
