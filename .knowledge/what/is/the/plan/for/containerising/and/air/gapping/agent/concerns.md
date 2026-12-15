---
status: green
revised_at: "2026-12-15T10:33:01+00:00"
---

David's vague plan (2026-12-15, Telegram msg 1149): containerise and air-gap CointOS concerns much more strongly, Severance-style.

Goals as stated:
- Another agent's transcripts are unreadable from outside its container at the filesystem level (example given: nobody reads cointelprofessional's transcripts from outside).
- An agent physically cannot access anything outside its own slice of David's life (cointelprofessional touches only Work; personal and other domains unreachable, not merely policy-masked).

Status: vague direction, not specced, nothing dispatched on it yet. Existing seams it would build on: station grants and directory masks, kt access policy, per-instance state directories under ~/.local/state/cointos*, and scheduler-managed processes.

Blocker: Not designed: container boundary per agent vs per identity class, transcript storage ownership and the parents' legitimate read path (parents currently inspect their own children), migration for live services, and runtime overhead.

Next check: revisit when David promotes this from vague plan to work; survey current confinement seams first.

Blocker: Not designed: container granularity, parent read-path for child transcripts, live-service migration, overhead.

Next check: Revisit when David promotes this to active work; survey current confinement seams first.
