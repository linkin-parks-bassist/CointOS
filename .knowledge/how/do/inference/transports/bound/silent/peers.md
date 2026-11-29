---
status: green
revised_at: "2026-11-27T11:08:20+11:00"
---

A silent upstream must not hold a shared inference slot forever. Native HTTP and Unix control calls default to a 300-second socket inactivity timeout; backend timeout overrides that default. Streaming data can continue beyond that elapsed duration when bytes keep arriving.

OpenAI-compatible requests default to a 10-second connect timeout and 300-second read-inactivity timeout, configurable through connect_timeout and read_timeout. An optional timeout remains the total request bound; no total deadline is imposed by default. This separates a silent connection from a long, active generation. Timeouts remain recoverable errors through existing scheduler/worker retry paths; completed external effects are not replayed by this policy.

Short native session/control acknowledgements use a separate 15-second timeout. Intentional native execution waits and event-wait tools are long-lived suspension mechanisms and are not cut off by a whole-turn timer.

Evidence: native_http.py, control_socket.py, model.forward and worker.py. tests/test_silent_peer_timeouts.py exercises silent HTTP responses with short fixture timeouts and checks finite native defaults. Existing native/cache and inference-recovery tests cover resumed transport paths. These bounds are not GPU performance benchmarks.
