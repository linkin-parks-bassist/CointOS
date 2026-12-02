---
status: green
revised_at: "2026-12-02T04:44:24+00:00"
---

`spawn_ephemeral` routes an omitted backend (or `backend="auto"`) through `cointos_router.route()`; a concrete backend ID bypasses routing. The selectors `hosted_default`, `local_default`, `hosted_fast` and `hosted_smart` also invoke routing against the requested station. `hosted_default` selects the hosted standard tier after privacy filtering, with local fallback for local-only stations.

`cointos/spawning.py:resolve()` resolves the station, its directory and grants, the parent/station provider intersection and the compaction setting before selecting a backend. It passes those values plus task `text`, `title`, `instructions`, optional `routing` hints and a `ResourceSnapshot` from cached dashboard telemetry. Hints are `purpose`, `time_sensitive`, `needs_intelligence`, `is_swarm` and `prefer_local`; they may be supplied top-level or inside `configuration`.

The router is local-first. It may choose a permitted hosted backend for intelligence-heavy, urgent, high-load or pressured swarm work. `~/Work` restricts hosted providers to `local` and `github-copilot`; `~/Personal` stays local. A `default_local_backend` from the parent definition or service config must identify a local backend. The resolved options include `routing_decision` (the router's `to_dict()`).

Operator guidance on which backend to choose: `global:how/to/route/subagents.md`.

Explicit backend selection keeps the original checks: unknown backend, provider/local-only permission, and the rule that only local agents may disable compaction.

![[local:what/is/the/cointos/router/package.md]]

Evidence: `cointos/spawning.py`, `cointos/service.py`, `cointos/mcp.py`, `tests/cointos/test_model_routing.py`.

Routing decisions expose provider and model as separate fields. The requested station determines directory policy and hosted provider preferences before selection. Regression coverage in `tests/cointos/test_model_routing.py` checks `hosted_default` resolves to Copilot/Sonnet 5.5 under Work, OpenAI/GPT-6.1-Sol at an unrestricted station, and local inference under Personal, using synthetic metadata without reading private directories.
