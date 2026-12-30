---
status: green
revised_at: "2026-12-30T14:24:16+00:00"
---

The directory row and agent header share `Agent.status` in `Model.kt`. A positive `active_children` count promotes idle, waiting, queued, active, ready and unknown to Running without displaying a count. Paused and terminal phases keep their own caption. The `refreshing_context` flag takes precedence: both the caption and dot description read “Refreshing”. See [[how/does/android/hub/animate/the/running/status/dot.md]] for motion.

The paired `overview` route adds `active_children`, `refreshing_context` and `address` without changing `actual_phase`. The server snapshot counts distinct current running origins across a persistent identity’s jobs or an ephemeral agent’s immediate children. An explicit null address marks a superseded execution, whereas older servers omit the field so Hub uses the row ID. These projections share the existing snapshot lifetime and roster polling. `test_paired_overview_tracks_running_origins_and_matching_context_holds` and `AgentMenuTest.directoryRowAndPersistentHeaderShowModelAlongsideDelegatedWorkAndContextHolds` exercise the contract.
