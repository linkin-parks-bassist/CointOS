---
status: green
revised_at: "2026-11-27T11:26:35+11:00"
---

A station binds cwd, native tools and MCP servers independently of identity, personal folder and inference backend. Defaults are permissive: omitted tools means all tools; omitted filesystem_roots means ordinary OS-user filesystem access. Explicit tool/filesystem lists can narrow access, including empty lists. No permission prompts or implicit cwd sandbox are required.

agent-events computes forbidden_roots from configured protected_roots and authoritative lineage, then runtime masks those directories while leaving the rest of the filesystem usable. Personal remains reserved for cointelpersonal and its actual descendants. A broad default cwd above a protected directory is allowed; cwd inside it is refused. Explicit path grants overlapping protected roots remain refused. Names and prompts do not confer lineage. Runtime's how/does/native/station/confinement/preserve/cwd/and/history.md owns enforcement and retained-session relocation.

Native tools use tools; core/provider tools use agent_tools, normally ["*"]. Children inherit configured ceilings and can narrow them. Jobs own their tree with a separate delegated parent knowledge grant, default read. knowledge_project adds the station: tree independently of cwd; it never replaces the personal tree used as the native MCP's cwd. Managed agents use a trusted launcher actor grant for ordinary KT access, with explicit denied/protected roots still enforced. Cross-project reads do not require an unattended agent to wait for human approval. Persistent agents and jobs use the normal knowledgetrees MCP. No agent-events knowledge facade is exposed.

Local-only privacy remains explicit: local_only rejects hosted inference/delegation and unauthorized disclosure to hosted recipients. Broad filesystem access is not an egress firewall. These exceptions are not removed by permissive defaults.

Folder-source and attachment checks recognize omitted filesystem_roots as broad access while preserving protected-path and provider-specific boundaries. A watch above a protected directory is allowed with traversal pruning: the protected subtree is neither enumerated nor read. A watch inside that protected root is refused. Relative watch paths resolve from the station directory. Attachments outside cwd are allowed within the configured provider file_root unless explicitly narrowed. list_backends exposes selectable public model metadata without endpoints or credentials; local-only callers see local backends.

Same-backend station changes can retain unfinished requests. Changed permissions require replacing that worker/native server while preserving the same session and canonical conversation; controller restart alone is insufficient. Do not force a Cointelpersonal replacement.

Evidence: grants.py, station_binding/tool dispatch in service.py, spawning.py, event_resources.py, sources.py and telegram.py; generated event/grant/source/attachment/backend tests and host runtime subprocess tests. Host mask testing caught and repaired an omitted canonical-path bug before deployment.
