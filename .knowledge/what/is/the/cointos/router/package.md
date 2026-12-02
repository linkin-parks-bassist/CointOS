---
status: green
revised_at: "2026-12-02T04:26:41+00:00"
---

`cointos_router/` is a standalone, standard-library-only package that picks an inference backend for a task from privacy policy, live resource pressure and task shape. It imports neither `cointos` nor `cointos_scheduler`; callers pass plain backend dicts, a `ResourceSnapshot` and optional config, and receive a `RoutingDecision`.

`policy.py` owns provider truth: `DEFAULT_DIRECTORY_RULES` limits `~/Work` to `local` plus `github-copilot` and `~/Personal` to `local`; `backend_provider` treats `location: local` as the `local` provider and otherwise uses `provider` or the name prefix; `directory_allowed_providers` intersects every matching path prefix; `effective_providers` intersects caller, station and directory limits; `filter_permitted_backends` also removes hosted backends when compaction is disabled.

`resources.py` owns `ResourceSnapshot` and `from_telemetry`, which reads model memory, headroom, generation load and active instances from a CointOS telemetry dict. A resident model is large at 4 GiB or when its bytes are unknown; small local models are at most 2 GiB. `filter_local_by_resources` keeps resident and explicitly small local backends that fit headroom, excludes competing locals with `resident large local model occupies memory budget`, and always keeps at least one local backend.

`classifier.py` owns `TaskProfile` and deterministic keyword classification over title plus text. Explicit hints override purpose, intelligence, urgency, swarm and local preference; high complexity forces intelligence and a `high_complexity` purpose when unset.

`router.py` applies the hard privacy and compaction filter, the physical resource filter, classification, then GPU pressure. Without those options its tier order is local-first: local when no hosted backend exists, when the task prefers local below the 12-load hard threshold, or by baseline. A `prefer_hosted` hint, or `hosted_default` on the station record (falling back to router config), selects the hosted standard tier. No provider or model is fixed in code: the choice is the station's `hosted_standard` backend, else the first of the station's `hosted_providers` (falling back to router `hosted_providers`, then every `standard_models` provider in config order) whose entry in `config.router.standard_models` (provider to backend id) is permitted and present, else `config.roles.hosted_standard`, else the hosted fast pick. `prefer_local` still wins. Privacy filtering runs first, so `~/Personal` stays local regardless. Hosted smart handles intelligence-heavy work and urgent or overloaded build/research/long-horizon work; hosted fast handles other urgent, overloaded or pressured swarm work. Selection prefers `opencode` over `github-copilot`, honours `config.roles` and local/QFN defaults, and falls back across tiers.

`cointos/spawning.py` calls `route()` when a spawn omits `backend` or passes `"auto"`, passing the resolved station and its directory, provider intersection, compaction and a cached-telemetry `ResourceSnapshot`; the spawn options carry `routing_decision`. `cointos/mcp.py` exposes the optional `routing` hints. The package is not yet used for CointOS discovery or `list_backends`; how/does/opencode/model/discovery/work.md owns advertisement.

Evidence: `cointos_router/policy.py`, `resources.py`, `classifier.py`, `router.py`; `cointos/spawning.py`, `cointos/service.py`, `cointos/mcp.py`; `tests/router/test_router.py`, `tests/cointos/test_model_routing.py`; `pyproject.toml` includes `cointos_router*`.
