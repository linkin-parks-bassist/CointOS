---
status: green
revised_at: "2027-01-02T08:36:11+00:00"
---

The directory row and agent header share `Agent.status` in `Model.kt`. A positive `active_children` count promotes idle, waiting, queued, active, ready and unknown to Running without displaying a count. Paused and terminal phases keep their own caption. The `refreshing_context` flag takes precedence: both the caption and dot description read “Refreshing”. See [[how/does/android/hub/animate/the/running/status/dot.md]] for motion.

The paired `overview` route projects `active_children`, `refreshing_context` and `address` without changing `actual_phase`. The server snapshot counts distinct current running origins across a persistent identity’s jobs or an ephemeral agent’s immediate children. An explicit null address marks a superseded execution, whereas older servers omit the field so Hub uses the row ID. These projections share the existing snapshot lifetime and roster polling.

Each paired row can carry `context` with numeric `used`, `limit` and `threshold`. The snapshot uses the current execution’s controller reading and scheduler telemetry with receipt fallback. A hold can span replacement, but the predecessor’s token count cannot. The controller threshold takes precedence over the service default (`_context_guard_threshold`, normally 0.80). A disabled guard yields a null threshold. The marker denotes the ratio warning, not a guarantee of when a handoff will occur; see [[how/does/proactive/context/rollover/work.md]].

`Mailbox.kt` parses usage for `AgentPage.kt`, which hides the meter without valid counts and draws a contrasting tick only for a valid threshold. The shared top panel uses `HeaderIdentity` with only a display name and `AgentStatus`. It takes no model metadata or extra content slot, so the same two lines serve every page. Model details on related-agent cards belong to the card, not the panel. `ContextOverviewTest` checks rendered marker pixels in both palettes. `AgentMenuTest` checks the header text and height across all four sections with hosted and local fixtures. The paired handler tests in `tests/cointos/test_dashboard.py` cover owner matching and projection.
