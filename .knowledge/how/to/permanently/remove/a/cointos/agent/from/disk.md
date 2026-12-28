---
status: green
revised_at: "2026-12-28T12:05:37+00:00"
---

The identity `delete` API stops execution, records a terminal state, and sweeps the identity's operational traces and managed folder. It still leaves historical events, tombstones and any external personal directory, so full disk removal needs explicit authorization beyond ordinary deletion. [[does/deleting/a/cointos/identity/remove/its/personal/tree.md]] owns exactly what deletion removes.

First delete through the controller, verify that the exact worker and server processes have exited, and confirm the automatic sweep finished. Identify the personal directory, current execution and retired executions from their owning records. Remove remaining identity/station/actor records, owned control records, addressed events, deliveries and acknowledgements, scheduler records and event rows, and exact personal/runtime directories. Preserve unrelated agents, shared repositories and their work, and never remove a folder another live identity still resolves to. Use narrowly scoped transactional SQLite edits when the administration API lacks a purge operation; enable `secure_delete` and checkpoint the affected databases. A filesystem deletion does not establish forensic erasure of SSD blocks or historical backups.

Check the scheduler separately because an idle instance can outlive its controller identity and runtime directory. For each confirmed execution ID, use the scheduler's POST /instances/{id}/delete. The scheduler keeps the deleted record. The /expiry/purge endpoint accepts ephemeral jobs only, while /expiry/retired applies a 14-day grace period to persistent instances.

For explicitly authorized immediate removal of orphaned persistent executions, use cointos_scheduler.retention.purge(root, ids, retired_before=time.time()) after verifying deletion. This uses the current time as the cutoff while retaining checks for live processes, pending retirement, active requests and workspace locks. Verify that the returned IDs match the targets and check for remaining records by ID, instance ownership and event owner. See cointos_scheduler/service.py and cointos_scheduler/retention.py.

Remove setup entries and stale operational references so reinstall cannot recreate the agent. Search knowledge trees and source for the current and former identity names; distinguish historical diagnostic evidence from active routing guidance. Recheck controller discovery, database ownership and exact directory absence.
