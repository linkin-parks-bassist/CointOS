---
status: green
revised_at: "2026-12-19T07:01:58+00:00"
---

In cointos_scheduler/halogen_control.py, install registers a uvicorn.access filter in the default and quiet HALOGEN_ACCESS_LOG modes. It suppresses HTTP 200 POST /control access lines, including the paired info and health probes normally sent every three seconds by engine.py. Non-200 responses and other routes pass through to the frontend’s existing logging policy. HTTP status alone cannot distinguish errors encoded in successful control responses. Full access logging remains available with HALOGEN_ACCESS_LOG=all. Probe frequency and the model cache are independent of this filter. See tests/scheduler/test_halogen_owner_cache.py.

On halomit, `cointos-halogen-weight-lock` (commit 7d7ae182) releases its workers when the locked `flash_serve` pid exits, so a planned Halogen cold reload no longer needs the helper stopped manually. Verify the replacement engine pinned and listened, the model endpoint and serialized health probe respond, and the helper has renewed its lock before closing maintenance. On a host still running an older helper, stop and restart `cointos-halogen-weight-lock` as the replacement loads; otherwise mlocked weights from the previous engine can depress MemAvailable below the startup pin threshold.
