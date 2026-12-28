---
status: green
revised_at: "2026-12-28T04:35:43+00:00"
---

**For TTS, pronounce CointOS “Coin toss.”**

![[how/to/deploy/or/restart/cointos/services/without/interrupting/in-flight/turns.md]]

**SQLite in CointOS:** Agents must obtain David’s explicit approval before introducing a new SQLite database or a new way to create one, including in workers and helpers. Explain the need, expected SSD writes and retention first. Existing databases and their established runtime lifecycle are covered by their current contracts.

**Telegram reply tracking:** Only `reply({"message_ids":[...], "text":"..."})` marks received Telegram messages handled (`send_message` alone does not; unhandled messages escalate after 10 min). Pass `text: ""` (or omit `text`) to mark handled silently. Treat related bursts on one in-flight task as one request: acknowledge the first if work takes time, fold follow-ups into one consolidated reply (skip extra acks unless a genuinely new question/correction/constraint arrives), and silently clear incorporated follow-ups with `text: ""` on long tasks. See [[how/do/agents/handle/received/telegram/messages/and/reply/tracking.md]].

![[how/do/agents/request/environment/improvements.md]]

![[what/is/the/cointos/resilience/and/fallback/policy.md]]

CointOS is the persistent agent environment: identities, stations, messaging, event streams and semantic triggers in the `cointos/` package. The CointOS Scheduler is a separate standalone module in `cointos_scheduler/`: a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager that creates an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. CointOS may run without the scheduler, for example with externally hosted agents; it reaches the scheduler only through the public `cointos_scheduler.client` contract. The standalone `cointos_router/` package selects a backend from provider privacy, resident-model pressure and task shape; it imports neither core package and selects a permitted local model for implicit spawns. The CointOS `list_backends` tool uses its provider policy. Legacy v1 lives only on git branch `archive/v1` (`archive/v1-final`).

`cointos_scheduler/` implements commanded execution, independent OpenCode daemons, retained native sessions and capability-aware local/hosted inference scheduling. `client.py` owns the public HTTP client; `local_client.py` and `private_session.py` integrate independently running native clients; `background.py` owns idle-only host commands with `background_guard.py` supervising process trees, `service.py` owns commands and scheduling, `worker.py` owns native sessions, `context.py` owns context-v1 projection, `control_socket.py` owns native safe steps and namespaced KV snapshots, `native_http.py` transports those over HTTP, `engine.py` and `halogen_control.py` own the independent Halogen service, `inference_control.py` owns scheduler controls and telemetry, and `store.py` owns durable receipts.

Android hub: `android/`. GTK4 prototype: `cointos/hub.py`. See [[what/is/the/cointos/desktop/hub/design.md]] and [[what/is/the/desktop/hub/implementation/plan.md]].

`cointos/` implements persistent identities, one-job recursively spawning ephemera, stations, durable messaging and pluggable event streams. `backend_access.py` owns each agent's sole backend grant; [[how/does/the/agent/backend/policy/authority/work.md]] specifies its contract. `service.py` owns identity, subscription, outbox, evaluation and caller-bound tools; `sources.py` owns filesystem, clock, startup, Telegram and module polling; `self_wake.py` supplies the optional activity-weighted persistent self-wake source ([[how/do/persistent/agents/wake/themselves.md]]); `event_resources.py` owns agent-created durable streams and producers; `context.py` owns agent folders and selected event windows; `knowledge.py` loads personal startup guidance and scoped KT tools; `execution.py` reconciles desired control intents against the scheduler's sole execution authority; `parentage.py`, `spawning.py` and `job_lifecycle.py` own child creation and lifecycle streams; `context_control.py` owns context pressure, holds, refresh and continuation; `lifecycle.py` routes exhaustion and death observations; `bundles.py` and `handoff.py` own portable import and ownership transfer; `transports.py` and `telegram.py` own external delivery and provider integration. `interactive_mcp.py` shares session registration and MCP transport between OpenCode and Codex; `how/do/codex/sessions/integrate/with/cointos.md` owns Codex integration; `how/do/agents/create/event/streams.md` covers native sources for managed and interactive agents.

`cointos_router/` owns its own policy, resources, classifier and router modules; what/is/the/cointos/router/package.md is the canonical answer and how/to/route/a/spawned/agent/to/a/model/backend/when/backend/is/omitted/or/auto.md owns spawn routing. Before delegating, see [[how/to/launch/a/cointos/child.md]] for exact arguments. Agents choose `local` or a permitted hosted backend. David controls local model selection, loading and unloading. Choose only models that meet task needs and preserve shared allowance through reset. Compare consumption rates, remaining capacity and time.

The repository contains `cointos_scheduler/`, `cointos_router/`, `cointos/`, `scripts/install`, `scripts/install-profile`, `systemd/` user units, `examples/`, `templates/`, `tests/scheduler/`, `tests/cointos/`, `tests/router/`, and this unified `.knowledge/` tree. Execution handles, identity, native transcripts, selected event context and backend cache state have separate lifetimes. Restarts preserve explicit holds and completed tool results; durable acceptance does not prove external effects.

`what/` owns requirements, public contracts, `what/is/the/spec.md` and remaining `what/is/the/plan.md`. `how/` owns operation, inference engine setup, confinement, cache reuse, event-context policy, messaging, schedules, transports, profiles and private retention. `where/` owns orientation and module mapping.

`why/` owns diagnostic causality and design rationale, including `why/is/the/scheduler/standalone/from/cointos.md` and `why/is/cointelprofessional/not/replying.md`.
