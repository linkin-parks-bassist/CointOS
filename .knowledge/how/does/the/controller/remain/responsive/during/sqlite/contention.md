---
status: green
revised_at: "2026-12-28T00:23:51+00:00"
---

Runtime execution state remains authoritative in SQLite; responsiveness does not justify stale answers or invented success. GET /instances/ID/status reads an atomic durable snapshot independently of native export. It returns input lifecycle metadata rather than retained text/context/history, and omits imported native history from the instance projection. Explicit /requests and transcript/session-export reads retain content access. Native transcript/tool outcomes remain OpenCode's authority.

store.request_metadata projects retained JSON in SQLite before Python parsing or HTTP serialization. Idle workers use the same read-only projection. With kernel database notifications and a native-process pidfd, they block until a real commit or process exit rather than re-reading on each maintenance tick. Unsupported environments retain bounded polling. Mutating admission/recovery loads authoritative records before writing. Measured status output fell from approximately 6.1 MB to 42 KB without deleting its 96 inputs. Generated status tests verify bounded output and one-snapshot state/revision consistency.

Worker admission uses store.queued_injections to read the owner's queued inject/wakes_wait inputs in order. Only native acceptance commits running/admitted_at. Active waits use commit notifications with a polling fallback. Recovery also checks native forms every second.

At generation boundaries, injection.pending reuses the controller's read-only connection and requests_admission_status index to find queued or running injections for one owner. It excludes the active ID and returns only IDs and admission times in row order. Exhausting each statement releases the WAL and exposes new commits on the next check. Older matches preserve the notice without interrupting generation. See test_injection_read_contention.

HTTP input admission moves its durable writer wait off-loop while retaining loop-affine worker/watch finalization: [[how/does/input/admission/remain/responsive/during/sqlite/contention.md]]. Other synchronous commands and finalization can still encounter contention.

The scheduler’s maintenance loop selects active and retiring metadata via instances_active_maintenance_v3. It wakes on demand and deadlines, with a default 30 second maintenance interval. Backend checks reuse the maintenance projection and revalidate under a write transaction before changes. Refresh preparation and finalization run off the event loop. SQLite WAL handles can emit CLOSE_WRITE even for reads; treating every close as a commit creates self-wake loops. Idle-worker and lifecycle watchers retain read-only connections and compare PRAGMA data_version, so only actual commits trigger work. Subscribe-before-query and replay cursors preserve ordering.

Native event processing and local admission each reuse a read-only connection. Shutdown waits for active database operations in those loops, activity reconciliation and retention before releasing their resources. Dispatch batches owner reads on a pool connection and checks data_version before reusing owner records. An owner change or commit forces a reload. Native observers skip writer transactions for repeated deltas only with stream logging suppressed and an existing progress receipt for that session and active request less than a second old. Observer cache entries expire on commits.

Diagnostic chunks use bounded ordered per-request batches: 25 ms, 8 KiB or 32 frames. Threshold enqueue does not await commit; backpressure applies at 64 KiB or 256 pending frames plus one inflight batch. Streaming does not commit every token/blank separator. Buffers drain before terminal/replay receipts and through error/cancellation. Transient storage failures retain order; permanent diagnostic failure cannot create a complete replay receipt. Cleanup releases inflight waiters even if diagnostics/metrics fail. Terminal state stays latched across separators; numeric metrics persist off-loop.

Evidence: store.py, execution_status.py, worker.py, lifecycle_push.py and service.py; generated status, worker-recovery, lifecycle-push, batching, inference-recovery, admission-contention and metrics tests. Mechanism tests establish neither GPU throughput nor native cache-hit performance.
