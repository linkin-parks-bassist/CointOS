---
status: green
revised_at: "2026-12-26T11:55:45+00:00"
---

Persistent agents, managed jobs and interactive OpenCode/Codex sessions must expose create_stream, configure_source, remove_source and list_sources through shared scoped handlers. Stable interactive origins own resources without identity rows. Registration and session_info must surface the native workflow and public knowledge. The toolkit must support combinations of sources, messages, agent emissions and semantic evaluators. Creating a stream is separate from starting a producer; sources must stay within actor filesystem, credential and plugin grants. Configuration, cursors and subscriptions survive service replacement and machine startup until explicitly disabled or removed.

Event sources support an open-ended range of observations without changing cointos-scheduler: filesystem creation/edit/deletion, repeating/calendar timers, specific deadlines, machine startup, Telegram bot messages and trusted plugin polls. Agent messages, lifecycle outcomes and emit_event publications use the same stream/subscription contract. Plugins do not own daemon creation or GPU scheduling.

![[how/do/persistent/agents/wake/themselves.md]]

The durable envelope carries id, seq, stream, type, payload, publisher, at and causation. Preserve meaningful source payloads and attribution rather than reducing all observations to generic instructions. Actor-less Telegram updates do not establish user authority. With allowed_chats, missing or unlisted chats become telegram.unbound_chat rather than normal routed chat messages.

emit_event targets an existing stream under the authenticated execution's publish grant. Stable operation IDs replay identical publication intent and reject conflicts. Publication acceptance is distinct from subscriber consumption or successful action. Cheap subscription filters and optional evidence-checking ephemeral evaluators coexist; the agentic-trigger owner governs semantic confirmation.

[[how/do/agents/create/event/streams.md]] owns the implemented creation/configuration tools, resource ownership and source edit/recovery semantics.

sources.py implements Linux `inotify`-driven filesystem watching (`FileWatcher`, respecting `forbidden_roots` with bounded fallback polling beyond 256 subdirectories) over snapshot diffing, interval/at/daily/cron schedules with timezone handling, Linux boot identity, Telegram getUpdates and importable poll modules. File changes that revert between scans are not guaranteed observable. Timers expose catch_up/latest missed-deadline policy; intervals and timestamps must be finite and intervals positive. Direct source creation normalizes single-file watches and rejects mixed schedule kinds before persistence. Single-file cursors preserve their file identity through deletion and recreation. Missing baseline paths can be registered before creation. Omitted daily/cron timezone defaults to UTC. Cron uses its configured timezone and picks the earliest future timestamp among each matching day's candidates. This matters across non-hour daylight-saving changes: normalized nonexistent wall times can fall after a later valid clock label. Nonexistent wall times use zoneinfo normalization; repeated times select their first occurrence. Ongoing instruction schedules retain their original request.

Cursor changes and source event/outbox writes commit together. A source error records visible source_status and retries at the configured interval without advancing progress. The controller supervises source tasks and restarts exited consumers. Source polling is separate from delivery, so one failed source does not own or block every outbox.

Telegram polling requires exclusive authorized bot ownership; nothing polls by default. Credentials stay in private controller environment/files. Historical ingestion and staged imports do not poll bots or wake agents; activation and guarded ownership transfer are separate.

Evidence: sources.py, cron.py, service.py and generated source/timer/recovery tests and tests/test_cron.py's Lord Howe spring-gap ordering regression. Mechanism fixtures do not establish semantic judgment, sustained live-source reliability or all timezone edges.
