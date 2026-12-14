---
status: green
revised_at: "2026-12-14T08:14:40+00:00"
---

`cache_snapshots.py` implements cache work under the scheduler's existing execution authority. Native `native.turn.complete` facts accept durable `idle_snapshots` commands bound to generation, native session and backend. External clients have no worker completion fact, so their last completed inference accepts the cache command instead. Capture rechecks ownership and inactivity under the backend pool lock. It never changes execution phase or removes a user hold. The native-event follower and maintenance replay pending commands; replacement preserves them. Superseded captures wake maintenance after settling. Failed capture retries at most three times without failing the agent.

Capture enumerates actual namespaced native residents, including client subowners, and checkpoints their exact native token history. Metadata receipts contain handles, token counts and accounted bytes. Diagnostics-disabled retained sessions may keep local operational cache; errors are sanitized. Completed-turn discard excludes capture. Model state and token IDs remain protected local inputs.

`model.step` and snapshot I/O settle their native worker thread before releasing the pool lock on cancellation. Interrupted requests can snapshot their actual native boundary before leaving the pool. Local event injection retains incomplete reasoning/text and waits for safe tool boundaries. Cache lookup restores only exact compatible prefixes; changed suffixes are rebuilt.

Qwen4-35B-A3B with prefix selection, prompt guards, resident history and named checkouts keeps its in-memory guard split and skips eager full-state saves during preparation. A full save serializes hybrid state and can block active inference for tens of seconds. Idle, interruption and retirement paths remain available. See tests/scheduler/test_step_observation.py.

For other snapshot backends, preparation captures cumulative leading system/developer prefixes plus shared-system, retained-history and assistant-opening guard boundaries. Optional native named checkouts supersede previous owner/slot handles. The logical 900-second episode expiry still selects fresh current context; physical initial-prefix checkouts can accelerate that selection without reviving old conversation.

When admission lacks resident memory, dispatch first reclaims a bound, snapshot-backed idle resident. It can then reclaim inactive same-namespace owners, preferring owners with compatible snapshots. Executing owners and unrelated namespaces remain protected. A cache miss falls back to prefix prefill rather than deadlocking admission.

Evidence: `test_external_client.py`, `test_idle_snapshots.py`, `test_native_step_cancellation.py`, `test_initial_cache_checkout.py`, `test_snapshot_portability.py` and `test_retire_responsiveness.py` cover acceptance, replacement, supersession, cancellation, holds, discard, private errors, cold selection and pressure. Slow `test_injection_boundaries.py` exercises the real native injection boundary. [[how/does/the/scheduler/restore/portable/inference/snapshots.md]] owns the engine-neutral restoration contract.
