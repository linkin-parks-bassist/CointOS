---
status: green
revised_at: "2026-12-03T08:53:11+00:00"
---

`run_diagnostic` in `cointos/health_sidecar.py` owns runner-level admission, including direct CLI invocations that bypass daemon scope admission.

The inherited `COINTOS_HEALTH_DIAGNOSTIC_DEPTH` defaults to zero. Zero admits a first responder; one admits its escalation; other or malformed values fail closed without routing or launching. Each worker receives depth+1 and a role prefix; escalation responders must continue repair without launching another diagnostic. Router bootstrap fallback stays at the same depth, and useful output still forbids replay.

A nonblocking filesystem flock keyed by alert type, target and depth coalesces concurrent invocations even when their event IDs differ. The first responder and its one escalation use separate locks. Contention returns success without creating another worker; the existing responder retains the obligation. Locks live in the configured health state directory's `diagnostic-locks` subdirectory. Files remain so concurrent callers cannot lock different inodes. The lock descriptor is inherited by the OpenCode worker, retaining admission if its wrapper exits while the worker remains alive. Closing all holders releases admission for a later retry.

This complements daemon scope adoption and concurrency accounting; it is not a shared memory budget or a permission boundary against deliberate environment changes. Existing already-running workers do not acquire the new guards retrospectively. No service restart or inference interruption is required for future runner invocations to load checkout code.

Regression tests in `tests/cointos/test_health_sidecar.py` cover one permitted escalation, recursive/invalid-depth rejection, distinct-event-ID coalescing, separate escalation admission, release after failure and unchanged fallback/no-replay semantics. Sidecar, guardian, native-error and messenger/CLI suites passed 64 tests plus 14 subtests against the staged runner and staged sidecar tests. These tests verify diagnostic amplification prevention, not the cause or prevention of kernel compaction storms.
