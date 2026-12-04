---
status: green
revised_at: "2026-12-04T06:34:37+00:00"
---

On a station with hosted options, call `list_backends` with the first argument object, then `spawn_ephemeral` with the second within five minutes. Omit `station` from both to use your current station.

```json
{"station":"cointelprofessional","budget":true}
```

```json
{"station":"cointelprofessional","backend":"<chosen-backend-id>","title":"Index verified findings","text":"Index the supplied verified findings and report the updated leaves.","model_choice":"This is sustained filing. The model supports tool use and the current Copilot allowance covers one pass."}
```

Pick an exact backend ID from the returned `backends` array and explain the real task, capability and budget tradeoff. A local choice on a mixed station requires the view to include that local ID and hosted alternatives. At a local-only station, send `text`, `backend` and a useful `title`. The tool has no `routing` argument. Use `id` to retry an identical request. `list_backends` also accepts `provider` and `compaction`.

For local inference use `backend="local"`. David controls local model selection, loading and unloading. Discovery supplies hosted choices only.

Choose by task requirements. Identify the reasoning, tools and context the job needs, then compare current-generation models permitted at the station. Verify release and capability details when the catalog does not supply them. Favor the smallest model that can do the work well, and compare expected usage with the live allowance and reset time. Use higher-grade reasoning when the task warrants it. Skip obsolete releases. OpenCode Personal is a last resort.
