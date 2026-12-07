---
status: green
revised_at: "2026-12-07T00:05:11+00:00"
---

The administration API has no in-place identity-ID rename operation. Change the addressed name by registering the replacement identity and retiring the previous identity through the existing control API. First quiesce the old owner, reconcile its pending requests and owned sources/subscriptions, and preserve its personal knowledge. Creation supports an explicit `personal_directory` so the successor can retain the same authored startup guidance and memory. Reconcile persona identifiers before waking the successor; existing `agent.json` is preserved by `context.register` and requires explicit configuration reconciliation.

Update reporting routes, templates, installers, startup guidance and active-peer announcements together. Verify the successor's model, station, messaging and knowledge access, and ensure the prior execution no longer consumes work. Never edit the live controller database to rename IDs: actors, execution parentage, delivery receipts and subscriptions have independent durable references. Existing messages and receipts retain their original identities as historical evidence.

Evidence: `identity_create`, `control_identity` and HTTP route dispatch in `cointos/service.py`; `register` in `cointos/context.py`.
