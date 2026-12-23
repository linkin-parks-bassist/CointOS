---
status: green
revised_at: "2026-12-23T12:50:52+00:00"
checked_at: "2026-12-14T01:34:30+00:00"
---

`cointos_scheduler/activity.py` follows the event stream (`GET <server_url>/api/event`, Basic auth `opencode:<password>`) of every running native OpenCode server. It keeps, in memory only, a content-free record per instance of its current session:

- `busy`: whether a turn is in progress.
- `doing`: `working` (turn underway without a more specific observation), `model` (step started), `thinking`, `writing`, `preparing` (tool input), `tool` (called) or `retrying`, or `idle` between turns.
- `tool`: the tool name during preparation or execution, kept only when it matches `[A-Za-z0-9_.:-]{1,64}`. For OpenCode's Code Mode this is `execute`; the MCP tools its script calls are not extracted.
- `since` (current step) and `turn_since` (current turn), as epoch seconds.

Execution start opens a turn. Step start indicates model wait. Reasoning and text start identify streaming activity. An end event alone gives no evidence of another model request. The tracker associates `session.tool.input.started` names with `session.tool.called` by ID, even when only the latter arrives. Success and failure close just the matching call. The latest running call takes precedence over incomplete inputs and unrelated streaming boundaries. Turn end, idle and stream loss clear pending calls. The in-memory correlation map stays private; status excludes call IDs and all inputs, outputs, reasoning, text and errors. Other sessions are ignored. Lines are split from raw chunks without a size limit because tool outputs can be megabytes.

The service starts one `Tracker` at startup (`service['activity']`). It reconciles which instances to follow, meaning non-external instances in a non-terminal state with a `server_url` and `session`, whenever the store's commit watcher fires, at most once per second. Streaming may produce frequent commits, particularly with stream logging enabled. A follower reconnects with backoff from 0.5 s to 30 s. While its stream is down, the instance's activity is unknown rather than stale. Agent workers survive scheduler restarts, so the follower lives in the scheduler process, and a scheduler restart starts following every running agent.

Change notifications are isolated per subscriber. `/telemetry/stream` registers one and pushes a named `activity` SSE event whenever activity changes or becomes unknown, so dashboard clients refresh without polling.

The dashboard resolves observations through `stateOf` (what/does/the/working/now/panel/show.md).

`GET /instances/<id>/status` and `POST /execution-summaries` include `activity` for the instance's current session, or null. CointOS's dashboard whitelists it (`_activity_view`). It also names the trigger of each running request from CointOS's own `deliveries` and `events` tables: the event's type, publisher, stream and payload `job` ID, never its content (`_turn_triggers`, indexed by `idx_delivery_request_id`).

Proof:

```bash
COINTOS_QUICK_LIMIT=1 .venv/bin/python -m pytest -q -p no:warnings tests/scheduler/test_activity.py tests/scheduler/test_throughput.py::StreamTests::test_stream_pushes_activity_wake_on_tracker_change tests/cointos/test_dashboard_activity_consistency.py tests/cointos/test_dashboard.py::DashboardTests::test_working_agents_carry_content_free_activity_and_the_trigger_of_their_running_turn
```

These tests cover the turn state machine, content-freedom and tool-name validation, following a fake native stream with authentication and a 3 MB tool output, forgetting activity when the stream ends, the status field, and the dashboard's whitelist and trigger projection.
