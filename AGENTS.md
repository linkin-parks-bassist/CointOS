# CointOS development

Use knowledge-tree tools to read this project's `what/is/the/spec.md` and `what/is/the/plan.md` before work. `.knowledge` is the sole maintained design and requirements source; update its owning answers with implementation and keep the plan to remaining work.

There are two things here: CointOS (`cointos`) and the CointOS Scheduler (`cointos_scheduler`). The scheduler is deliberately standalone for modularity: a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager that creates an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. CointOS can run without it, for example with externally hosted agents.

Keep execution, native OpenCode daemons and inference scheduling in `cointos_scheduler`, and keep identity, station, messaging, event-source, subscription and semantic-trigger policy in `cointos`. `cointos` consumes the public `cointos_scheduler` client contract. Evaluator findings and observed facts are distinct.

Legacy CointOS v1 is preserved on git branch `archive/v1` (tag `archive/v1-final`) as extraction evidence only. Use disposable/generated test state and preserve live inhabitants, sessions, assignments and explicit holds.
