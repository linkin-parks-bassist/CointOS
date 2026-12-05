---
status: green
revised_at: "2026-12-05T06:38:32+00:00"
---

Before an operator-approved outage, run `cointos maintenance begin cointos scheduler inference --seconds 600 --reason "Gufo decode benchmark"`, selecting only the required targets. Inspect with `cointos maintenance status`. Restore and verify the services and run `cointos maintenance end`. All commands accept --profile. The transient service expires independently. The CLI creates a user-manager unit on standalone hosts or requests system-manager authorization when the root guardian unit is installed. Reinstall older guardian snapshots before using this pathway. The window neither stops services nor grants authority for a future outage. Arrange bounded restoration independently on hosts without a guardian.

The sidecar retains covered service and dependent pipeline observations in its local events log with maintenance details. It skips launching a responder only when the matching service is inactive, deactivating or activating within the approved window. Uncovered targets, unit failures, wedges and expired windows retain ordinary detection. The guardian recognizes only its system manager's UID/profile-specific transient unit and still restores failed services. See cointos/health_guardian.py, cointos/health_sidecar.py and the health guardian and sidecar tests.
