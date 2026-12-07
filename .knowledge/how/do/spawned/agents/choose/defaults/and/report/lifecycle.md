---
status: green
revised_at: "2026-12-07T03:22:46+00:00"
---

Persistent agents and ephemera can call `spawn_ephemeral`. Each job records its owning persistent identity separately from `parent_job`, the stable immediate-parent job origin when nested. Retry IDs are scoped to that immediate parent, and there is no nesting-depth cap. Actors retain their owning identity for protected-root and disclosure enforcement without making the persistent owner a nested job's direct parent.

Each spawned ephemeral receives a unique pronounceable `name` (`cointos/names.py`) and an optional short human-readable `title` describing its purpose. Both `name` and `title` are emitted in `tool_views.job()` receipts, preserved across revivals, and combined as `"{name} — {title}"` (or `name`) for the scheduler session title, TUI viewer window, and dashboard table. Callers can list their owned children with `list_ephemera(state="active"|"all"|"completed"|"failed"|"stopped"|"paused", limit=25)` and address them by either `id` or case-insensitive `name` in `ephemeral_status`, `control_ephemeral`, `revive_ephemeral`, `read_transcript`, and `send_message`.

Startup guidance names the immediate parent and explains messaging, waiting and explicit job completion. Compact spawn/status receipts expose the direct parent without an ancestor list or separate owner-identity field. Internal parentage retains ownership for authorization. Spawn text remains the caller's text without a second appended completion contract. Only the direct parent receives the automatic `agent.lifecycle.ORIGIN` subscription; nested subscriptions target that parent's current execution and follow its revival/replacement. `notify_parent:false` opts out, and removed subscriptions remain removed. Lifecycle payload `parent` names the direct parent.

Agent-tool spawn requires job `text` and an exact backend ID. Backend selection, privacy limits and internal routing are owned by:

![[local:how/to/route/a/spawned/agent/to/a/model/backend/when/backend/is/omitted/or/auto.md]]

Compaction defaults on and only local agents may disable it. Station inherits from the actual parent; nested jobs inherit that parent's narrowed native and agent tool ceilings. Scheduling weight defaults by class: an identity's direct children get the configured ephemera weight, an interactive session's direct children get the interactive weight, and deeper jobs inherit their parent job's weight (how/are/scheduling/priorities/configured.md). Additional stations require a grant. Configuration exposes `instructions`, `compaction`, event-delivery policy, `priority`/`weight` (only weight affects scheduling), `parent_knowledge`, `notify_parent`, `tools`, `agent_tools` and `routing`.

Identity-wide `child_instructions`: [[how/to/set/standing/instructions/for/managed/children.md]].

Every job gets its own retained tree. `parent_knowledge` defaults to `read`; `none` disables it and `read_write` permits writes. The ordinary knowledgetrees MCP binds `parent:` to the immediate parent's tree. The MCP starts in the job's personal folder independently of station cwd, and local-only restrictions remain even when parent knowledge is disabled.

The durable admission receipt freezes resolved options and initial input. The optional `id` is a retry key; omit it for new work and reuse it only for identical intent. Recovery consults canonical runtime state before creating or resubmitting anything. Execution-scoped input IDs prevent cross-controller collisions. Exhaustion replacement and revival preserve origin, immediate parentage, `name`, and `title`.

[Agent tool receipts and transcript selection](how/should/agent/tools/return/results/without/flooding/context.md) defines result availability, completion receipts and mandatory indexed reads.

Ephemera can wait and converse across turns. See [[how/do/ephemeral/jobs/wait/for/events/and/complete.md]] for their job-scoped completion authority and evaluator reporting. Their direct parents can list, query, control, and revive them; siblings cannot.

Evidence: `parentage.py`, `spawning.py`, `priorities.py`, `job_lifecycle.py`, `lifecycle.py`, `service.py`, `tool_views.py`, `names.py`, `tests/cointos/test_ephemera_naming_and_listing.py`, `tests/cointos/test_priorities.py`.

`ephemeral_status(id=..., include_result=true)` reads the child’s recorded completion result under parentage authorisation, without an additional provider-policy gate. The native transcript can settle separately.
