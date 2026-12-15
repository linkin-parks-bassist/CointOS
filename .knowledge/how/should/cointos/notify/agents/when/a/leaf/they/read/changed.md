---
status: green
revised_at: "2026-12-15T10:24:32+00:00"
---

David's decision (2026-12-15, Telegram msgs 1135 and 1137): leaf-update notifications are a CointOS integration, NOT a knowledgetrees core feature. The kt toolkit stays independent and general.

Behaviour wanted: when an agent reads a leaf into its context it registers an interest in that leaf. While that leaf is plausibly still in the agent's context, if any OTHER agent edits it, the reader receives an event saying the leaf changed, so it can decide for itself whether to re-read instead of acting on stale information. The editing agent never receives an event for its own edit.

Ownership split:
- CointOS owns the whole feature: the read ledger, the interest window, and event routing to readers.
- kt core contributes only what it already exposes — leaf addresses and revision hashes from whole reads and rewrites — and gains no CointOS-specific behaviour.
- CointOS detects edits by observing the tree (filesystem or git) or by wrapping the kt calls its own agents make; either way the coupling is one-directional, CointOS depending on kt.

Open questions: how the read ledger expires interest without reliable context-window introspection (approximate off context refresh, compaction and exhaustion); event volume for hot leaves; whether renew counts as a notifying edit.

Status: proposed, not yet specced. Design it before implementing.

Blocker: Design undecided: read-ledger expiry policy, edit-detection route (watch vs wrap), event volume control, whether renew notifies.

Next check: Survey the existing kt integration surface in cointos/knowledge.py and draft the design leaf.
