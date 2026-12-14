---
status: green
revised_at: "2026-12-14T13:46:36+00:00"
---

The identity `delete` API stops execution, records a terminal state, and sweeps the identity's operational traces and managed folder. It still leaves historical events, tombstones and any external personal directory, so full disk removal needs explicit authorization beyond ordinary deletion. [[does/deleting/a/cointos/identity/remove/its/personal/tree.md]] owns exactly what deletion removes.

First delete through the controller, verify that the exact worker and server processes have exited, and confirm the automatic sweep finished. Identify the personal directory, current execution and retired executions from their owning records. Remove remaining identity/station/actor records, owned control records, addressed events, deliveries and acknowledgements, scheduler records and event rows, and exact personal/runtime directories. Preserve unrelated agents, shared repositories and their work, and never remove a folder another live identity still resolves to. Use narrowly scoped transactional SQLite edits when the administration API lacks a purge operation; enable `secure_delete` and checkpoint the affected databases. A filesystem deletion does not establish forensic erasure of SSD blocks or historical backups.

Remove setup entries and stale operational references so reinstall cannot recreate the agent. Search knowledge trees and source for the current and former identity names; distinguish historical diagnostic evidence from active routing guidance. Recheck controller discovery, database ownership and exact directory absence.
