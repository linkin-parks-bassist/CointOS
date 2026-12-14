---
status: green
revised_at: "2026-12-05T13:13:24+00:00"
checked_at: '2026-12-14T01:34:30+00:00'
---

`cointos_scheduler/activity.py` follows the event stream (`GET <server_url>/api/event`, Basic auth `opencode:<password>`) of every running native OpenCode server. It keeps, in memory only, a content-free record per instance of its current session:

- `busy`: whether a turn is in progress.
- `doing`: `model` (waiting on the model), `thinking`, `writing`, `tool` or `retrying`, or `idle` between turns.
- `tool`: the running tool's name, kept only when it matches `[A-Za-z0-9_.:-]{1,64}`. For OpenCode's Code Mode this is `execute`; the MCP tools its script calls are not extracted.
- `since` (current step) and `turn_since` (current turn), as epoch seconds.

Only state names, tool names and times are kept, never text, reasoning, tool inputs, outputs or errors, and nothing is written to the store. The native events that drive it are `session.execution.started/succeeded/failed/interrupted`, `session.idle`, idle `session.status`, `session.step.started`, `session.reasoning.started/ended`, `session.text.started/ended`, `session.tool.input.started` (which carries the tool name), `session.tool.success/failed` and `session.retry.scheduled`. Events for other sessions on the same server are ignored. Lines are split from raw chunks with no size limit, because tool outputs can be megabytes.

The service starts one `Tracker` at startup (`service['activity']`). It reconciles which instances to follow, meaning non-external instances in a non-terminal state with a `server_url` and `session`, whenever the store's commit watcher fires, at most once per second. Commits arrive with every streamed delta, which is why it is limited to once per second; nothing polls. A follower reconnects with backoff from 0.5 s to 30 s. While its stream is down, the instance's activity is unknown rather than stale. Agent workers survive scheduler restarts, so the follower lives in the scheduler process, and a scheduler restart starts following every running agent.

The dashboard header and Working now table share `isWorking`: scheduler running/queued phase, active inference, or busy native activity. Tool work between scheduler input turns therefore counts in both places. Unknown runtime observations are displayed as unknown, never as all agents idle. `tests/cointos/test_dashboard_activity_consistency.py` runs the page's actual JavaScript against generated mixed tool/inference/unknown snapshots.

`GET /instances/<id>/status` adds `activity` for the instance's current session, or null. CointOS's dashboard whitelists it (`_activity_view`). It also names the trigger of each running request from CointOS's own `deliveries` and `events` tables: the event's type, publisher, stream and payload `job` ID, never its content (`_turn_triggers`, indexed by `idx_deliveries_request`).

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings tests/scheduler/test_activity.py tests/cointos/test_dashboard.py::DashboardTests::test_working_agents_carry_content_free_activity_and_the_trigger_of_their_running_turn
```

These tests cover the turn state machine, content-freedom and tool-name validation, following a fake native stream with authentication and a 3 MB tool output, forgetting activity when the stream ends, the status field, and the dashboard's whitelist and trigger projection.
