---
status: green
revised_at: "2026-12-08T00:53:46+00:00"
---

Cointelprofessional is authorised to use local inference and work-provided GitHub Copilot. Its backend policy must retain `["github-copilot", "local"]`. Its own inference uses `local_cointelprofessional`; Copilot is available for work delegation. This is David's standing requirement.

![[how/does/the/agent/backend/policy/authority/work.md]]

The recurrence was caused by the retained `agent.schedule.cointelprofessional` stream carrying `["local"]`. The 8:30am timer inherited that label, and the previous delivery handler intersected it into the identity's backend allowance. Subsequent Telegram receipts inherited the narrowed identity label. Restoring only the identity left this producer able to repeat the failure.

The installed replacement removes event-delivery and controller grant writers and migrates declared authority into a single policy record. Professional's authenticated catalog exposes 25 Copilot models, including `github-copilot/gemini-4-neon`, and reports Copilot allowance. The first controller restart preserved the existing execution ID and migrated all agent rows without duplicate grant fields. Its owned schedule, Telegram and work-file stream labels, including old incorrectly local-only labels, permit the authorised local/Copilot route. Additional restart verification is in progress.
