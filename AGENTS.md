# CointOS development

Use knowledge-tree tools to read this project's `what/is/the/spec.md` and `what/is/the/plan.md` before work. `.knowledge` is the sole maintained design and requirements source; update its owning answers with implementation and keep the plan to remaining work.

Keep execution, native OpenCode daemons and inference scheduling in `agent_runtime`, and keep identity, station, messaging, event-source, subscription and semantic-trigger policy in `agent_events`. `agent_events` consumes the public `agent_runtime` client contract. Evaluator findings and observed facts are distinct.

Legacy CointOS v1 is preserved on git branch `archive/v1` (tag `archive/v1-final`) as extraction evidence only. Use disposable/generated test state and preserve live inhabitants, sessions, assignments and explicit holds.
