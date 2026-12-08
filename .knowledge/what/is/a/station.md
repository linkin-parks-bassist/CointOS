---
status: green
revised_at: "2026-12-08T00:51:42+00:00"
---

A station binds cwd, native tools and MCP servers independently of identity, personal folder and inference backend. Defaults are permissive: omitted tools means all tools; omitted filesystem_roots means ordinary OS-user filesystem access. Explicit tool/filesystem lists can narrow access, including empty lists. No permission prompts or implicit cwd sandbox are required.

cointos computes forbidden_roots from configured protected_roots and authoritative lineage, then runtime masks those directories while leaving the rest of the filesystem usable. Personal remains reserved for cointelpersonal and its actual descendants. A broad default cwd above a protected directory is allowed; cwd inside it is refused. Explicit path grants overlapping protected roots remain refused. Names and prompts do not confer lineage. Runtime's how/does/native/station/confinement/preserve/cwd/and/history.md owns enforcement and retained-session relocation.

Native tools use tools; core/provider tools use agent_tools, normally ["*"]. Children inherit configured ceilings and can narrow them. Jobs own their tree with a separate delegated parent knowledge grant, default read. knowledge_project adds the station: tree independently of cwd; it never replaces the personal tree used as the native MCP's cwd. Managed agents use a trusted launcher actor grant for ordinary KT access, with explicit denied/protected roots still enforced. Cross-project reads do not require an unattended agent to wait for human approval. Persistent agents and jobs use the normal knowledgetrees MCP. No cointos knowledge facade is exposed.

Each logical agent's backend allowance has one durable owner: `backend_policies`, managed by `cointos/backend_access.py`. Stations and initial identity definitions supply creation defaults once; their stored copies cannot change an existing agent's grant. Child agents inherit the immediate parent's canonical policy, and continuations retain the same record under their job origin. Timers, receipts, event delivery, station edits and runtime reconciliation do not mutate grants.

![[how/does/the/agent/backend/policy/authority/work.md]]

Stream and event `allowed_providers` labels govern disclosure of particular content. Local execution can consume local content, and selected hosted executions must satisfy its labels. Reading an event does not rewrite backend permissions. Directory privacy still restricts execution below protected paths, and Copilot remains reserved for the real work subtree. Operator-configured public contacts permit explicitly authored reports across provider and sandbox peer restrictions. [[how/does/agent/messaging/work.md]] owns reporting and correlated replies.

Folder-source and attachment checks recognize omitted filesystem_roots as broad access while preserving protected-path and provider-specific boundaries. A watch above a protected directory is allowed with traversal pruning: the protected subtree is neither enumerated nor read. A watch inside that protected root is refused. Relative watch paths resolve from the station directory. Attachments outside cwd are allowed within the configured provider file_root unless explicitly narrowed. `list_backends` reads the caller's canonical backend policy and applies execution-directory rules before exposing model metadata or provider capacity. See [[how/to/inspect/model/choices/and/live/provider/capacity.md]].

Same-backend station changes can retain unfinished requests. Changed permissions require replacing that worker/native server while preserving the same session and canonical conversation; controller restart alone is insufficient. Do not force a Cointelpersonal replacement.

Evidence: grants.py, station_binding/tool dispatch in service.py, spawning.py, disclosure.py, event_resources.py, scheduled_ephemera.py, parentage.py, bundles.py, sources.py, telegram.py, and cointos_scheduler/service.py; generated event/grant/source/attachment/backend tests and host runtime subprocess tests.
