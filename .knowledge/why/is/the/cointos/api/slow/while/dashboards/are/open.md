---
status: green
revised_at: "2026-11-26T01:15:04+11:00"
---

The complete /api/ledger contains retained tasks, system contexts and historical state. A live measurement during the assisted standalone soak returned about 15.4 MB. Repeatedly copying and JSON-encoding it consumes GIL time and bandwidth even when a caller needs only numeric counters; old multi-dashboard measurements showed median inbox latency0.62s and p95 1.7s under that load. Those historical timings are not current service guarantees.

/api/telemetry now projects only scheduler controls, per-thought numeric progress/decode counters, smoothed performance, gateway memory headroom and model footprints from the owning ledger under one lock. It excludes prompts, task history, tool definitions and system contexts. The full /api/ledger contract remains available unchanged. Generated tests ensure large canary prompt/history data does not enter telemetry.

The standalone agent-events dashboard uses /api/telemetry for its frequent refresh and falls back to /api/ledger only when an older gateway returns404 for the small route. Network errors do not cause repeated full-ledger fetches. Its browser refreshes remain nonoverlapping and its server caches numeric samples briefly. Legacy CointOS dashboard clients still use the full ledger; their settled-history polling has not been redesigned in this change.

models.metadata caches GGUF parsing by file identity; per-poll model parsing is no longer the old dominant cost. Memory sampling and process/window scans were minor in the earlier profiler sample. Inbox deadlines and retry behavior remain owned by how/do/cointos/agents/use/cointos/tools/and/messages.md.

Evidence: gateway.telemetry_view and /api/telemetry route, tests/test_gateway_telemetry.py, agent_events/telemetry.py and generated dashboard compatibility tests. Confirm deployed payload size and ordinary API responsiveness separately from software checks.
