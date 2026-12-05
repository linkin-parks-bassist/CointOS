---
status: green
revised_at: "2026-12-05T05:51:58+00:00"
---

On a station with hosted options, call `list_backends` with the first argument object, then `spawn_ephemeral` with the second after choosing a backend. Omit `station` from both to use your current station. `cointel` is the profile name. Use a granted station ID such as `cointelprofessional` only when specifying a station.

```json
{"station":"cointelprofessional","budget":true}
```

```json
{"station":"cointelprofessional","backend":"<chosen-backend-id>","title":"Index verified findings","text":"Index the supplied verified findings and report the updated leaves."}
```

Read the top-level `usage` summary to compare provider allowances. Each model row also includes its applicable usage. For a quota question alone, call `get_provider_usage` with an optional provider and station.

Pick an exact backend ID from the returned `backends` array. On a mixed station, compare local and hosted options before choosing. At a local-only station, send `text`, `backend` and a useful `title`. The tool has no `routing` argument. Use `id` to retry an identical request. `list_backends` also accepts `provider` and `compaction`.

For local inference use `backend="local"`. The `serving` field reports the model ID from the live local endpoint. David controls local model selection, loading and unloading. Discovery supplies hosted choices only.

A hosted choice must meet the task’s requirements and fit the shared allowance until reset. Estimate the total usage of the job and any parallel children at that model’s rates. Compare it with the remaining capacity, time until the tightest reset, and usage expected before then. Keep headroom for David and other jobs. Unknown capacity does not establish budget fit. Choose the smallest current-generation model that also meets the reasoning, tool and context requirements. If no hosted choice fits, consider suitable local inference, a smaller job, or a later reset. Verify release and capability details when the catalog lacks them. Skip obsolete releases. Apply [[global:what/are/david/s/model/choice/preferences.md|David’s model preferences]] for writing intended for other people and for routine work.
