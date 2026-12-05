---
status: green
revised_at: "2026-12-05T13:20:57+00:00"
---

`cointos_scheduler/worker_recovery.py` owns automatic worker/native-server crash recovery in the durable instance `worker_recovery` record. Process watchers and native launch/setup/exit handlers report failures to this authority. There is no process-local crash counter that can reopen a stopped loop after controller replacement.

The default `worker_crash_limit` is three consecutive failures. At the limit the instance becomes failed (an existing pause stays paused), unfinished work and native sessions are retained, and automatic restarts stop until an explicit resume clears the record. `worker_stable_seconds`, default 60, defines a healthy interval before prior failures clear; launch starts that interval. Both settings are validated at controller startup.

Reaching the limit emits one durable `daemon.crash_loop` lifecycle fact with component, failures, limit and `retrying:false`. Lifecycle SSE, CointOS parent job lifecycle streams and the independent health sidecar consume it. Sidecar dispatch contains metadata only and uses its durable replay cursor and duplicate suppression. This event does not itself send a Telegram message.

Brozer's December 5 loop was a Python `KeyError: context` in `prepare_native_context`, outside request execution recovery: a valid plain-text queued input omitted optional context. Each worker replacement died before executing it. The context optionality fix preserves existing native identity context for these inputs. It was not an OpenAI authentication failure. The loop generated running/death/interruption events that accumulated behind context refresh and then flooded Amateur.

The scheduler/controller and health-sidecar changes are deployed. Controller replacement preserved the worker/native-session IDs of Amateur, Personal and Professional. Already-running workers retain their loaded Python modules; native-server failure counting takes effect on their next worker start. Future workers load the shared implementation immediately. Amateur's CointOS MCP bridge was reconnected independently to load message transport recovery while preserving its conversation.

Evidence: `tests/scheduler/test_autonomy_control_recovery.py`, `test_worker_recovery.py`, `test_prepare_native_context.py`, `test_lifecycle_push.py`, and `tests/cointos/test_native_error_sidecar.py`. These generated checks cover durable cutoff, duplicate death, explicit resume, native boot failures, optional context, lifecycle transport and sidecar dispatch.
