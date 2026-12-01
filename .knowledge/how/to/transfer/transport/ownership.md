---
status: green
revised_at: "2026-11-25T15:39:09+11:00"
---

handoff.py transfers one configured source unit to an already staged profile. The profile migration.json names its identity, source unit, target units, ownership marker/drop-in and trusted source-format exporter. The console command is cointos-console --profile NAME handoff.

First reconcile target queued/running/interrupted/failed validation work. Handoff stops only the named original consumer, captures fresh source state, validates and reimports it while target sources/sinks remain disabled, writes an ownership marker and a ConditionPathExists backstop for the old service, disables its autostart, enables the target profile and activates the staged import. A failed source capture restarts the original consumer; no target source was activated. If activation acknowledgement is lost, retry observes the active import rather than reseeding a live cursor. The marker prevents ordinary source-unit startup from creating duplicate bot polling.

rollback first validates the ownership receipt before stopping any service. It refuses when any event follows the handoff event-sequence watermark, or unresolved delivery exists, preserving both stores for reverse-transfer reconciliation. Old receipts without that watermark require reconciliation. Before new user work arrives, it stops target polling/executions/controllers, disables target autostart, removes its source backstop, restores the source's original enabling state and starts the old consumer. Original archives are not deleted. This is not a promise of automatic reverse migration after new work.

The cursor_snapshot importer transfers polling positions into an explicitly prepared clean bundle without reading chat history; it refuses unresolved source deliveries and any supplied historical events.

Tests/test_handoff.py and tests/test_transfer_guards.py exercise ordering, ownership intent, source enabling-state retention and capture-failure recovery with generated fixtures. Actual service changes are an assisted deployment boundary; they do not establish sustained autonomous correctness. Cointel Amateur alone is the authorized port; Professional and Personal are outside its scope.
