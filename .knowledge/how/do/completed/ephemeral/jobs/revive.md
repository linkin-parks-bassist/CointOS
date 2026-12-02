---
status: green
revised_at: "2026-12-02T03:12:30+00:00"
---

Revival creates a new incarnation of a retained logical job. It does not undo the predecessor's completion or mutate its result. The origin handle and job knowledge tree stay stable; current_job follows successor links to the current execution. Old logical addresses and new execution addresses both remain valid message targets without duplicate delivery.

The parent can call revive_ephemeral(id=OLD_HANDLE,operation=STABLE_ID,text?). Omitted text restores the native history into a waiting incarnation without inventing a model request; provided text is the new admitted input. Replaying the same operation reuses that incarnation, while changed payload under the same operation refuses.

Sending an addressed message to a completed/failed retained job also requests revival. Publication commits first. The ordinary outbox owns recipient resolution, outage retry, stable delivery-derived revival identity and the one original input. Its inbox subscription's revive-on-delivery policy calls the same revival path. Other streams do not silently resurrect a dissolved job. The sender receives message acceptance, not the retained transcript or a claim that execution succeeded.

The controller validates parent ownership, current parent holds, station/tool ceilings, model locality and predecessor status. It imports retained opencode.projected.v1 history through the public scheduler create API, reuses frozen spawn admission and atomically reserves/binds the successor through shared lifecycle machinery. Failed predecessors are retired before replacement. A removed automatically selected backend is reselected through `cointos_router` from permitted backends; an explicitly chosen backend is not silently replaced. Retried superseded replacements cannot overwrite a newer binding. Existing inbox delivery settings survive reconciliation, while deleted jobs do not regain enabled inboxes. Pending admission converges through the existing spawn reconciler; there is no separate revival scheduler.

Deleted tombstones and explicit paused/stopped work are not revived. A genuinely unavailable/pruned native transcript or job tree refuses a blank fresh replacement; addressed delivery records an undeliverable reason. Temporary runtime failures retain the accepted event for retry. Artifact retention is a separate policy and determines how long revival remains possible.

Mandatory current job guidance is added to projected instructions when absent, preserving the existing personal tree/persona. Parent and job-private data stays within authorized task/lineage boundaries; importing history does not grant an unrelated sender access to it. Completed external effects and the immutable old result remain evidence.

Evidence: service.py, lifecycle.py and generated tests/test_events.py revival regressions cover native-history payload retention, both addresses, parent wake after unsubscription, one input across lost acknowledgement/replay, distinct completion incarnations and truthful missing-artifact refusal. tests/test_push_pipeline.py also exercises actual pinned-native export/import, a waiting restored incarnation and subsequent explicit completion through real MCP, with normal polling set to 999 seconds. The lower worker's committed-input notification, not a shortened polling interval, wakes the restored session.
