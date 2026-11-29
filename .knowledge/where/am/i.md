---
status: green
revised_at: "2026-11-30T08:48:58+11:00"
---

CointOS consolidates the commanded agent execution runtime (`agent_runtime/`) and the persistent identity and event layer (`agent_events/`) into one repository and Python distribution. Legacy CointOS v1 is preserved on git branch `archive/v1` (tag `archive/v1-final`) as extraction evidence only.

`agent_runtime/` implements commanded execution, independent OpenCode daemons, retained native sessions and capability-aware local/hosted inference scheduling. `client.py` owns the public HTTP client; `local_client.py` and `private_session.py` integrate independently running native clients; `service.py` owns commands and scheduling, `worker.py` owns native sessions, `context.py` owns context-v1 projection, `control_socket.py` owns native safe steps and namespaced KV snapshots, `native_http.py` transports those over HTTP, `engine.py` and `halogen_control.py` own the independent Halogen service, `inference_control.py` owns scheduler controls and telemetry, and `store.py` owns durable receipts.

`agent_events/` implements persistent identities, one-job recursively spawning ephemera, stations, durable messaging and pluggable event streams. `service.py` owns identity, subscription, outbox, evaluation and caller-bound tool policy; `sources.py` owns filesystem, clock, startup, Telegram and module polling; `event_resources.py` owns agent-created durable streams and producers; `context.py` owns agent folders and selected event windows; `knowledge.py` loads personal startup guidance and scoped KT tools; `execution.py` reconciles desired control intents against the lower runtime's sole execution authority; `parentage.py`, `spawning.py` and `job_lifecycle.py` own child creation and lifecycle streams; `lifecycle.py` routes exhaustion and death observations; `bundles.py` and `handoff.py` own portable import and ownership transfer; `transports.py` and `telegram.py` own external delivery and provider integration. `interactive_mcp.py` shares session registration and MCP transport between OpenCode and Codex; `how/do/codex/sessions/integrate/with/cointos.md` owns Codex's tools and inbox behavior.

The repository contains `agent_runtime/`, `agent_events/`, `scripts/install`, `scripts/install-profile`, `systemd/` user units, `examples/`, `templates/`, `tests/runtime/`, `tests/events/`, and this unified `.knowledge/` tree. Execution handles, identity, native transcripts, selected event context and backend cache state have separate lifetimes. Restarts preserve explicit holds and completed tool results; durable acceptance does not prove external effects.

`what/` owns requirements, public contracts, `what/is/the/spec.md` and remaining `what/is/the/plan.md`. `how/` owns operation, inference engine setup, confinement, cache reuse, event-context policy, messaging, schedules, transports, profiles and private retention. `where/` owns orientation and module mapping.

`why/` owns diagnostic causality, including `why/is/cointelprofessional/not/replying.md`.
