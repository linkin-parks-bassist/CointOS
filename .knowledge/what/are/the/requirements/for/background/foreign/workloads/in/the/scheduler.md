---
status: green
revised_at: "2026-12-28T04:45:22+00:00"
---

David's requirement (28 Dec 2026): the scheduler must accept foreign workloads - host processes that are not CointOS agents, such as a training run - and let them soak up GPU dead air instead of being orchestrated by hand. Background work runs only while nothing non-background wants the GPU and is evicted immediately when something does, so all work can be queued and the low-priority part fills the gaps automatically.

Today's mechanism it must fit: selection is one weighted lottery over eligible admitted contenders using a single positive finite `priority` (defaults identities 1000, interactive 100, ephemera 2). Strict selection levels are a rejected regression, so background cannot become a hard level that replaces the lottery. Local admission orders the wait queue by descending priority and may preempt strictly lower-priority active slots; native inference calls are nonpreemptible, so safe preemption points can be far apart. The scheduler now admits supervised host processes as a background class (cointos_scheduler/background.py, cointos:how/to/run/background/gpu/commands/with/the/scheduler.md); what remains is deploying it, which needs a scheduler-service restart and David's approval.

Required behaviour:
- Background is an admission class layered on the lottery: foreign work is admitted only while no non-background contender is eligible or queued for the GPU.
- Arrival of non-background work evicts background work: graceful stop first, kill after a bounded grace period. Eviction latency is measurable and reported, not assumed instantaneous, because a foreign process holding VRAM takes time to release it and must checkpoint its own progress to resume.
- Durable state: a scheduler restart must not orphan supervised processes.
- Public surface: submit, list and stop over the scheduler's HTTP contract plus a shell CLI; telemetry distinguishes waiting-on-contention from running, with a configurable cap on concurrent background jobs and a tunable typical background priority.
- One named authority owns the phase transitions; no second competing state machine or shadow phase flags.

First intended customers are the nightly retrain and detector-training sweeps. Deploying it needs David's explicit OK, since it means restarting the scheduler service.
