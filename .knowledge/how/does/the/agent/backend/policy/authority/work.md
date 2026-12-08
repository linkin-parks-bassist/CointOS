---
status: green
revised_at: "2026-12-08T01:06:41+00:00"
---

Each logical agent has one durable `backend_policies` record, owned by `cointos/backend_access.py`. Persistent identities use their identity ID; job continuations use the stable job origin. `providers: null` means unrestricted and a list is the explicit provider grant. Catalog, allowance and spawn selection read a materialized view of that record through `parentage.resolve` and `backend_access.bind`.

Creation consumes an explicit declaration or a station default once. Child admission reads the immediate parent's canonical grant inside its committing transaction; stale parent snapshots cannot supply permissions. Agent rows, retained definitions, job options and delegated station snapshots do not store a second grant. `storage.put` routes agent records through `prepare_record`, which consumes initial declarations and strips stale provider copies without changing an existing policy. `backend_access.set_policy` is the single update handler. Administrators read or explicitly replace the policy using `GET` or `PUT /identities/ID/backend-policy` (or `/ephemera/ID/backend-policy`), with `{"providers":["local","github-copilot"]}` as an example PUT body.

Timers, event labels, Telegram receipts, station edits, backend rebinds and controller metadata synchronization cannot rewrite this grant. Disclosure labels still govern whether particular content can be sent to a selected execution; they never become backend permissions. Existing directory privacy and provider placement rules remain enforced when selecting execution locations.

Startup migration consumes legacy copies once and removes them, including the materialized `agent.json` copy that delivery compares against the recorded definition. Explicit identity declarations establish the initial grant in preference to accumulated delivery taint. An existing canonical policy wins every migration replay, including after stale full-record writes. No timer or polling repair resets permissions.

The requirement comes from David's instruction that every agent have exactly one state determining available backends. Source evidence is `backend_access.py`, `storage.py`, `parentage.py`, `spawning.py` and `service.py`. Generated tests in `test_backend_access.py` and `test_list_backends.py` cover migration, stale writes, logical continuation and repeated timer/receipt delivery. The editable installation is deployed. Migration restored Professional's declared local/Copilot grant, and its authenticated catalog reports all 25 Copilot models plus live allowance. Repeated controller restarts preserve that policy and the retained execution ID.
