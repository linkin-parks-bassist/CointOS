---
status: green
revised_at: "2027-01-01T04:59:42+00:00"
---

Persistent startup behavior belongs in the personal knowledge tree. `context.identity_directory` resolves explicit `personal_directory`, retained `private_tree` parent, then `controller-root/identities/<id>`. `context.identity_knowledge` retains a configured tree when no directory override exists. That folder owns `agent.json`, events, context windows and memory; station cwd and process `HOME` do not relocate artifacts.

`context.configuration` runs `kt info --no-prove --tool-args` with the personal folder as cwd so startup carries compact MCP tool signatures. `agent.json` `startup_knowledge` selects additional personal leaves; common guidance is inlined while rare procedures remain links. Selected leaves, inlines, global procedure/orientation and system orientations participate in prefix caching.

![[how/do/direct/provider/workers/receive/startup/context.md]]

Installed public runtime/event documentation is automatically available to identities and ephemera, independently of parent-tree grants:

![[how/do/agents/access/installed/system/knowledge.md]]

`knowledge.bootstrap` creates fresh persona, common-event, exhaustion and task guidance while preserving authored startup. Legacy `identity.md` migrates only when its persona is covered, archiving the original under `legacy/`.

The scheduler's `worker.NATIVE_HARNESS` supplies the shared OpenCode build prompt. Shared event guidance treats related user-message bursts on one in-flight task as a single request ([[how/do/agents/handle/received/telegram/messages/and/reply/tracking.md]]): acknowledge the first if work takes time, fold follow-ups into one reply, and silently clear incorporated follow-ups with empty-text `reply`.

The ordinary `knowledgetrees` MCP is the sole agent-facing knowledge interface. Its per-folder registry/access-state storage binds the global tree, installed public system trees, and `station:` (from `knowledge_project` or station cwd when present). Managed launches derive `KT_ACTOR` from the trusted root identity via `knowledge._actor_name` (falling back to `managed-agent`; interactive lineages resolve to `interactive`). `knowledge.environment()` preserves existing actor defaults and authorized per-root overrides instead of overwriting with `default: allow`: per-root-only dicts that omit `default` keep it omitted, explicit `ask` (from `access_revoke`) and `deny` entries survive `on_demand_roots` refreshes, and current station `forbidden_roots` are enforced as actor-level denies alongside `managed-deny-*` (removing obsolete managed denies when `forbidden` shrinks).

`cointos_scheduler/worker.py:environment()` strips inherited scheduler KT variables and propagates `KT_ACTOR`, `KT_CONFIG`, `KT_GLOBAL_ROOT`, and `KT_ACCESS_STATE_DIR` from `station.mcp.knowledgetrees.environment` into the agent daemon environment for non-sandboxed agents, so shell, MCP, and startup (including child jobs) share one consistent binding. Ephemera start in their own personal folder with `parent:` registered only when parent knowledge is granted. `knowledge:false` omits the MCP and strips KT variables without a facade.

Packaged `cointos/knowledge_bootstrap.md` matches `knowledgetrees/example/how/to/use/knowledgetrees.md`. Evidence: `cointos/knowledge.py`, `cointos/context.py`, `cointos/service.py`, `cointos_scheduler/worker.py`, and `tests/cointos/test_unattended_knowledge.py`, `test_knowledge_startup.py`, `test_installed_knowledge.py`.
