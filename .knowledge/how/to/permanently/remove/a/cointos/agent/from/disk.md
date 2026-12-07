---
status: green
revised_at: "2026-12-07T07:33:21+00:00"
---

The identity `delete` API stops execution and records a terminal state, but leaves files and historical records. A full disk removal requires explicit user authorization beyond ordinary deletion.

First delete through the controller, verify that the exact worker and server processes have exited, and remove the public-contact grant and subscriptions. Identify the personal directory, current execution and retired executions from their owning records. Remove their identity/station/actor records, owned control records, addressed events, deliveries and acknowledgements, scheduler records and event rows, and exact personal/runtime directories. Preserve unrelated agents, shared repositories and their work. Use narrowly scoped transactional SQLite edits when the administration API lacks a purge operation; enable `secure_delete` and checkpoint the affected databases. A filesystem deletion does not establish forensic erasure of SSD blocks or historical backups.

Remove setup entries and stale operational references so reinstall cannot recreate the agent. Search knowledge trees and source for the current and former identity names; distinguish historical diagnostic evidence from active routing guidance. Recheck controller discovery, database ownership and exact directory absence.
