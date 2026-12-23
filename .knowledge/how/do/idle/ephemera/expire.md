---
status: green
revised_at: "2026-12-23T12:50:52+00:00"
---

Set `ephemeral_retention_seconds` in the global CointOS profile (`~/.config/cointos/cointel.json` on halomit). Restart the controller to apply changes. The default is 86400 seconds. Use a positive finite number.

Each ephemeral origin has one deadline across its executions, including revivals. The controller checks existing and new ephemera on startup and at intervals of up to a minute. It considers registration, disconnection, completion, tool activity, addressed events, deliveries and scheduler activity. It eliminates recently active origins before looking up events by timestamp and deliveries by event ID. It rechecks controller activity before claiming an origin. An idle held, waiting or completed ephemeral can expire. Before expiry, [[how/do/completed/ephemeral/jobs/revive.md]] applies.

Expiry silently removes the origin, actor bindings, owned resources and subscriptions, related event and delivery records, control and observation state, and temporary trees. Durable cleanup retries scheduler retirement, record and workspace deletion and removal of archived event projections. The scheduler checks PID and start time before stopping a terminal worker. Old PID fields alone caused needless shutdown work and a client timeout during a large purge. Retry safely tolerates missing records and directories. Before deleting expired inference records, scheduler purge collects their inference IDs and removes inference-keyed metrics and chunk events, plus metrics whose body names an expired instance, so no metrics or diagnostic chunks outlive their only instance mapping. Persistent identities and independently owned working directories survive. This is application-level cleanup. It cannot retract messages already seen by a recipient or undo outside effects.

Persistent agents keep their current execution even when stopped. A separate sweep at startup and every 30 minutes prunes superseded persistent sessions 14 days after both the recorded retirement (when available) and the latest scheduler stop or delete. Legacy sessions without retirement metadata use the stop or delete timestamp. The controller checks actor ownership and excludes current executions. The scheduler requires a stopped or deleted worker with no live process, locked workspace, unfinished inputs or pending cache retirement. Cleanup removes the old worker directory, scheduler records, actor binding and previous transcript. Identity folders and unrelated files survive.

Evidence lives in `cointos/expiry.py`, `cointos_scheduler/retention.py`, the authenticated scheduler expiry endpoints, `tests/cointos/test_expiry.py` and `tests/scheduler/test_workspace_retention.py`.
