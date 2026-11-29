---
status: green
revised_at: "2026-11-26T12:08:11+11:00"
---

Legacy Coin wakeups, retained requests and follow-up watches are transferred through the pure importers/coin_work.py bundle mapping. Wakeups become timer sources plus subscriptions with stable IDs, schedule/deadline/timezone data and original instructions; paused settings and cursor provenance are retained. Requests become obligations and follow-ups become task_watches. The mapping does not resume the retired CointOS factory or claim underlying tasks are finished.

A local identifier-only reconciliation against the frozen legacy registries found all seven wakeups, one retained request and twelve follow-up watches in the standalone cointel event store, with zero missing IDs. No message or task text was exported for that check. migration-reconciliation.json under ~/.local/state/coin2os-qualification retains aggregate evidence. Current source enablement, one-shot completion and later user edits have separate lifecycles; an imported record is evidence of retained intent, not successful execution.

The generated scheduled-source reconstruction tests preserve instructions, cursors, pending outbox work and explicit disablement across service replacement. Live station/boot/retirement settings belong to how/to/migrate/cointel/amateur.md.
