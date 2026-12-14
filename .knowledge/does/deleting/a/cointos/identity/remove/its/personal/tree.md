---
status: green
revised_at: "2026-12-14T13:46:28+00:00"
---

No for a personal folder outside the managed state root. The ordinary identity `delete` control marks the identity and runtime execution deleted, cancels unfinished execution requests, stops the worker, and (since commit `0ab2d0ca`) sweeps the operational traces it owns: subscriptions, sources and cursors, actors, backend policy, context control, obligations, watches, scheduled ephemera, telegram reply state, an unused dedicated station, and the managed folder `root/identities/<id>`.

The folder sweep skips `root/identities/<id>` while another non-deleted identity resolves to the same folder through its own `personal_directory`, the parent of its `private_tree`, or the legacy `<id>` layout. That guard exists because a successor identity registered against a predecessor's managed folder lost its `agent.json` when the predecessor was deleted, so every delivery failed with `ENOENT` until the folder was re-materialized from the recorded definition. Deletion never touches an external `personal_directory`; a successor keeps such a folder regardless.

The tombstone identity record, historical events and accepted deliverables remain. Deletion is a terminal control transition, separate from retention policy: reconcile pending work first, because cancelling an unfinished request is not completing it. Evidence: `_cleanup_deleted_identity` and `control_identity` in `cointos/service.py`; `tests/cointos/test_identity_delete_cleanup.py` owns the regression checks. Separate privacy retention can redact old event or native-session content; [[how/does/event/private/retention/work.md]] owns that policy.
