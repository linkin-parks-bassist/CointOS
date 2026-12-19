---
status: green
revised_at: "2026-12-19T06:49:43+00:00"
---

At worker launch, cointos_scheduler/worker.py settings sets snapshots to false for direct OpenCode and runtime-provider stations with a .git marker in the resolved station directory or an ancestor. This includes linked worktrees. Other stations inherit OpenCode defaults. Existing processes retain their loaded settings. Git history remains available, but per-step file undo is unavailable for new edits in these checkouts. This does not change native inference snapshots, session persistence or independent clients. See tests/scheduler/test_worker_file_snapshots.py.
