---
status: green
revised_at: "2027-01-02T06:00:14+00:00"
---

Persistent identities can use `schedule_event` with an id, retained user message and exactly one of `at`, `daily`, `cron` or `every_seconds`. Named timezones/offsets apply through the normal timer source. The service binds its source name to `schedule.IDENTITY.ID`, creates `agent.schedule.IDENTITY` and subscribes only that identity. No model-generated target or source namespace can impersonate another agent.

`schedules` lists the caller's retained source records. `cancel_schedule` accepts the full returned source ID or its local suffix, disables future polling and cancels still-pending deliveries from that source. Already admitted/executing work is not silently interrupted. Ephemera do not receive the persistent schedule tools in their catalog. For a job timer, use `create_stream`, `configure_source(kind="timer")`, and `subscribe_events`, then end the turn to go idle; timer events wake the job through ordinary event delivery. Timer payloads retain the original instruction alongside `scheduled_at` (omitting mutable poll timestamps so retries on the same due occurrence stay idempotent; the event envelope records observation time `at`). Their disclosure labels never mutate backend grants; [[how/does/the/agent/backend/policy/authority/work.md]] owns that state.

An event-history policy must include the agent's schedule stream when earlier timer events should remain in its rotating history. Current schedule occurrences are still supplied as current input. Durable source cursors prevent repeating one occurrence on restart; `missed=catch_up` or `latest` chooses elapsed-deadline behavior. New recurring work still requires a user request; having the tool does not confer authority to invent it.
