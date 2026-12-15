---
status: green
revised_at: "2026-12-15T10:34:21+00:00"
---

David's vague plan (2026-12-15, Telegram msgs 1149, 1153): containerise and air-gap CointOS concerns much more strongly, Severance-style.

Goals as stated:
- Another agent's transcripts are unreadable from outside its container at the filesystem level (example given: nobody reads cointelprofessional's transcripts from outside).
- An agent physically cannot access anything outside its own slice of David's life (cointelprofessional touches only Work; personal and other domains unreachable, not merely policy-masked).

David's refinement (msg 1153): parent→child transcript access is already compatible — child ephemera have descendant stations, so a parent's legitimate read rides the containment boundary rather than punching through it. The remaining wrinkle is the talking-to-maintainers level (cross-boundary maintainer messaging); David is thinking about that later.

Status: vague direction, not specced, nothing dispatched on it yet. Existing seams it would build on: station grants and directory masks, kt access policy, per-instance state directories under ~/.local/state/cointos*, and scheduler-managed processes.

Blocker: Not designed: container granularity (per agent vs per identity class), the maintainer-messaging wrinkle across boundaries, live-service migration path, and runtime overhead.

Next check: revisit when David promotes this to active work; survey current confinement seams first.
