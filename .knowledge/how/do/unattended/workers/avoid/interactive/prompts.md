---
status: green
revised_at: "2026-11-27T11:06:34+11:00"
---

Managed workers run autonomously without a human terminal responder. Ordinary granted tools remain allowed; the interactive question tool is disabled even under wildcard tool grants. The native harness directs genuine clarification through event messaging instead of invisible dialogs. Explicit filesystem/privacy denials remain enforced.

During execution and interrupted-turn recovery, the existing input-admission loops check pending native forms at most once per second. worker.cancel_unattended_forms uses OpenCode's supported GET /api/session/{sessionID}/form and DELETE /api/session/{sessionID}/form/{formID}?message=... endpoints. It cancels pending forms with an unattended/messaging explanation; it does not fabricate answers, grant forbidden access or touch answered forms. Known knowledge permissions should be preauthorized by the upper layer, so ordinary authorized reads do not need this fallback.

Controller replacement does not update already-loaded workers. Adoption follows how/do/scheduler/workers/adopt/code/updates.md, preserving native sessions and explicit holds; protected private workers are not forcibly replaced.

Evidence: worker.py settings/NATIVE_HARNESS/cancel_unattended_forms/work/recover_with_input_admission. tests/test_unattended_forms.py launches the real native application against generated state without inference, cancels a pending form and verifies an answered form stays answered. test_permissive_access.py verifies broad ordinary tools and the disabled question tool. These tests do not claim arbitrary third-party plugins can never misbehave.
