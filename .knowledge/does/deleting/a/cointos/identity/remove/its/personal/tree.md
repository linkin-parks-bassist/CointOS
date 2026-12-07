---
status: green
revised_at: "2026-12-07T00:08:09+00:00"
---

No. The ordinary identity `delete` control marks the identity and runtime execution deleted, cancels unfinished execution requests and stops the worker. It does not remove the identity's personal knowledge directory. This makes it possible for an explicitly registered successor to retain that directory through `personal_directory` after the old execution is stopped.

Deletion is a terminal control transition, separate from retention policy. Existing historical receipts remain, and old addressed names are excluded from normal peer discovery. Reconcile pending work before deletion; cancelling an unfinished request is not completing it.

Evidence: `control_identity` in `cointos/service.py`, its `list_identities` handler, and the stop/delete control branch in `cointos_scheduler/service.py`. Separate privacy retention can redact old event or native-session content; [[how/does/event/private/retention/work.md]] owns that policy.
