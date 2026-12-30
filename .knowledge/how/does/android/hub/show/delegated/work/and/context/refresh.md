---
status: green
revised_at: "2026-12-30T13:24:32+00:00"
---

Home and the agent header share `Agent.status` in `Model.kt`. When the parent is idle or waiting, a positive `active_children` count makes the dot and caption read Running with a job count. Paused and terminal phases keep their own caption. A matching `context_control.holds` takes precedence as Refreshing context. The count remains visible during a handoff.

The paired `overview` route adds `active_children`, `refreshing_context` and `address` without changing `actual_phase`. The dashboard snapshot counts distinct current running origins across a persistent identity’s jobs or an ephemeral agent’s immediate children. An explicit null address marks a superseded execution, whereas older servers omit the field so Hub uses the row ID. These projections share the existing snapshot lifetime and roster polling. `test_paired_overview_tracks_running_origins_and_matching_context_holds` and `AgentMenuTest.homeAndAgentHeaderShowDelegatedWorkAndContextHolds` exercise the contract.
