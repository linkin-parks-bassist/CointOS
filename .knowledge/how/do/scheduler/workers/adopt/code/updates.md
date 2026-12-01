---
status: green
revised_at: "2026-11-26T11:57:45+11:00"
---

Controller replacement deliberately preserves worker processes and native OpenCode sessions through KillMode=process and ensure_worker adoption. It does not reload Python code in those already-running workers. New worker code takes effect on the next worker start: natural exit/recovery, an explicitly authorized stop/resume, applicable configuration/backend replacement or machine startup.

Do not force a protected private agent restart merely to adopt source edits. Retained native context, private retention and explicit user holds remain binding constraints. A repeated process/session ID verifies preservation, not adoption of new worker instructions. Deployment reports must distinguish controller-loaded fixes from worker code awaiting replacement.

The retry_at deadline fix is present in worker.py and tested through a real pidfd/inotify worker fixture. A worker loaded before that fix can still sleep indefinitely on a quiet root until a later SQLite commit or native process exit. Incidental writes from other work can wake it, but that is not a deadline guarantee. The controller does not own or rewrite request retry_at; adding a second compatibility timer/writer solely for old workers has not been adopted.

Evidence: systemd units, service.ensure_worker/startup/cleanup, worker._wait_for_commit/work and test_hosted_request_recovery.py. The source-only adoption review found no clean hot-reload mechanism for existing workers. Native application upgrades and worker Python updates have separate process lifetimes.
