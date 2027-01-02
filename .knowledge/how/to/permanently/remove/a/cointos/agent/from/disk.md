---
status: green
revised_at: "2027-01-02T08:54:35+00:00"
---

For authorized logical removal, use the controller wipe operation in [[how/does/android/hub/overview/control/and/wipe/agents.md]] directly. Do not precede it with ordinary delete because that sweep drops actor bindings used to identify historical executions. Ordinary delete retains history and a tombstone; [[does/deleting/a/cointos/identity/remove/its/personal/tree.md]] describes the distinction.

The controller uses scheduler POST /expiry/wipe with {"ids":["execution-id"]} for managed executions. This terminates each execution under its control lock before purging both persistent and job records without the retention grace period. A busy workspace or pending KV retirement returns {"done":false,"pending":[...]} so the controller reports 503. Retry the same operation until it succeeds. Verify discovery, scheduler ownership, events and exact managed directory absence.

External personal folders, unrelated workspaces, externally delivered copies and operator setup entries are outside the endpoint. For separately authorized disk cleanup, establish exclusive ownership before removing any remaining private directory. Check setup entries so reinstall cannot recreate the identity. For orphaned executions verify exact ownership independently before using the scheduler operation. Logical deletion cannot establish forensic erasure of SSD blocks or backups.
