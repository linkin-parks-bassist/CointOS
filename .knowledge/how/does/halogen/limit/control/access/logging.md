---
status: green
revised_at: "2026-12-19T07:01:58+00:00"
---

In cointos_scheduler/halogen_control.py, install registers a uvicorn.access filter in the default and quiet HALOGEN_ACCESS_LOG modes. It suppresses HTTP 200 POST /control access lines, including the paired info and health probes normally sent every three seconds by engine.py. Non-200 responses and other routes pass through to the frontend’s existing logging policy. HTTP status alone cannot distinguish errors encoded in successful control responses. Full access logging remains available with HALOGEN_ACCESS_LOG=all. Probe frequency and the model cache are independent of this filter. See tests/scheduler/test_halogen_owner_cache.py.

On halomit, stop the separate cointos-halogen-weight-lock user service before a planned Halogen cold reload and start the helper again as the replacement loads. Otherwise mlocked weights from the previous engine can depress MemAvailable below the startup pin threshold. Verify the model endpoint, serialized health probe and renewed lock before closing maintenance.
