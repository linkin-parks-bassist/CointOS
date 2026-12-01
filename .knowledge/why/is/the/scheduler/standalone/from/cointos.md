---
status: green
revised_at: "2026-12-01T16:54:29+11:00"
---

There are two systems, and they are deliberately separate: CointOS (`cointos`) and the CointOS Scheduler (`cointos_scheduler`). The scheduler is standalone for modularity, so CointOS can run without it, for example purely with externally hosted agents. CointOS reaches local execution only through the public `cointos_scheduler.client` contract and never imports scheduler internals; the scheduler operates with CointOS stopped or absent and imports nothing from `cointos`.

The scheduler is a pre-emptive, priority-weighted, time-slice based inference scheduler and KV-cache manager. It aims to create an impression of long-term parallelism by mimicking traditional CPU scheduling at much larger scales, including timescale. That is the vocabulary to use for it; it is not an "event layer" or a "runtime" component of CointOS.

The naming is a clean break. No compatibility packages, shims, legacy installer migration or former package names preserve the earlier `agent_events`/`agent_runtime` layout. CointOS v1 remains historical evidence only on git branch `archive/v1` (tag `archive/v1-final`), not a supported code path.
