---
status: green
revised_at: "2027-01-02T13:41:58+00:00"
---

**For TTS, pronounce CointOS “Coin toss.”**

![[how/to/deploy/or/restart/cointos/services/without/interrupting/in-flight/turns.md]]

**SQLite in CointOS:** Agents must obtain David’s explicit approval before introducing a new SQLite database or a new way to create one, including in workers and helpers. Explain the need, expected SSD writes and retention first. Existing databases and their established runtime lifecycle are covered by their current contracts.

**User replies:** Persistent identities use `reply(message_ids=[...], text=...)` for received messages. Only `reply` marks Telegram messages handled. Group related fragments and acknowledge the first if work takes time. See [[how/do/agents/handle/received/telegram/messages/and/reply/tracking.md]] for configured timeouts and silent handling.

![[how/do/external/sessions/reply/to/dashboard/chat.md]]

![[how/do/agents/request/environment/improvements.md]]

![[what/is/the/cointos/resilience/and/fallback/policy.md]]

CointOS is the persistent agent environment: identities, stations, messaging, event streams and semantic triggers in the `cointos/` package. The CointOS Scheduler is a separate standalone module in `cointos_scheduler/`: a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager that creates an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. CointOS may run without the scheduler, for example with externally hosted agents; it reaches the scheduler only through the public `cointos_scheduler.client` contract. The standalone `cointos_router/` package selects a backend from provider privacy, resident-model pressure and task shape; it imports neither core package and selects a permitted local model for implicit spawns. The CointOS `list_backends` tool uses its provider policy. Legacy v1 lives only on git branch `archive/v1` (`archive/v1-final`).

![[where/are/the/cointos/modules.md]]

CointOS Hub (Android and Linux Desktop, Compose Multiplatform): `android/` (`shared/`, `app/`, `desktop/`), launched on Linux via `scripts/cointos-hub-desktop` or `scripts/install-desktop-hub`. See [[what/is/the/cointos/desktop/hub/design.md]] and [[what/is/the/desktop/hub/implementation/plan.md]].

`cointos_router/` owns its own policy, resources, classifier and router modules; what/is/the/cointos/router/package.md is the canonical answer and how/to/route/a/spawned/agent/to/a/model/backend/when/backend/is/omitted/or/auto.md owns spawn routing. Before delegating, see [[how/to/launch/a/cointos/child.md]] for exact arguments. Agents choose `local` or a permitted hosted backend. David controls local model selection, loading and unloading. Choose only models that meet task needs and preserve shared allowance through reset. Compare consumption rates, remaining capacity and time.

The repository contains `cointos_scheduler/`, `cointos_router/`, `cointos/`, `android/`, `scripts/install`, `scripts/install-profile`, `systemd/` user units, `examples/`, `templates/`, `tests/scheduler/`, `tests/cointos/`, `tests/router/`, and this unified `.knowledge/` tree. Execution handles, identity, native transcripts, selected event context and backend cache state have separate lifetimes. Restarts preserve explicit holds and completed tool results; durable acceptance does not prove external effects.

`what/` owns requirements, public contracts, `what/is/the/spec.md` and remaining `what/is/the/plan.md`. `how/` owns operation, inference engine setup, confinement, cache reuse, event-context policy, messaging, schedules, transports, profiles and private retention. `where/` owns orientation and module mapping.

`why/` owns diagnostic causality and design rationale, including `why/is/the/scheduler/standalone/from/cointos.md` and `why/is/cointelprofessional/not/replying.md`.
