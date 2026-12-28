---
status: green
revised_at: "2026-12-28T08:18:54+00:00"
---

Requirements: [[cointos:what/are/the/requirements/for/background/foreign/workloads/in/the/scheduler.md]].

Use the scheduler controller token. Commands run as the scheduler OS user with its environment and output streams, null stdin and the requested absolute working directory. Supply an argument array, not shell text. Use an absolute interpreter for a training environment. Avoid secrets in arguments because the scheduler retains job records.

```bash
root=~/.local/state/cointos-scheduler/NAME
cointos-scheduler background --root "$root" submit --id run42 -- /opt/train/bin/python train.py --resume
cointos-scheduler background --root "$root" list
cointos-scheduler background --root "$root" stop run42
```

Authenticated POST /background accepts `{"id":"run42","cwd":"/work","argv":["/opt/train/bin/python","train.py","--resume"]}`. Supply an optional stable id for replay; changing the specification under that id fails. GET /background lists receipts. POST /background/run42/stop with {} cancels queued work or requests teardown; wait for stopped to confirm. GET /telemetry includes active and queued background jobs without command lines and distinguishes waiting_for foreground from capacity.

Scheduler JSON settings: max_concurrent_background (default 1, zero suspends admission), background_priority (positive finite, default 1, overridable per submission as priority), background_grace_seconds (default 1, range 0–60). Free slots take the highest queued priority first with oldest queue time breaking ties.

On hosts with systemd-run and a user bus, service.bounded_scope places each attempt under cointos-workers.slice with the same memory limits as an agent worker (10 GiB high, 12 GiB max, 1 GiB swap). The guard stays outside that scope to report workload failure. Without systemd-run or a bus, the guard starts the command directly.

Any unpaused queued local inference, including a waiter outside the active slots, or an executing local call including direct upstream forwarding, revokes all jobs. Hosted requests and idle seats do not compete. This covers local GPU demand visible to this scheduler only. The controller waits for teardown before local dispatch; a timeout reports uncertain GPU release. Linux sends SIGTERM to the workload group before forced cleanup of remaining descendants after grace. Scheduling delays, uninterruptible kernel work and asynchronous VRAM release prevent an instantaneous or hard real-time guarantee. Model weights can remain resident.

Eviction relaunches the same command from scratch when idle, so implement checkpointing and safe replay in the workload. On controller death each Linux subreaper sees pipe EOF; an inherited lock prevents replacement admission before cleanup. background.Background owns phases in the existing scheduler records store. The guard reports exit or revocation, never requeues work. Missing receipts fail as uncertain rather than replaying possible completed effects. Successful exits complete and other exits fail. This is trusted process supervision, not a sandbox or a guarantee against simultaneous loss of supervisor and controller.

Evidence: cointos_scheduler/background.py, background_guard.py, service.py, cli.py and tests/scheduler/test_background.py (run all cases with `python3 -m pytest tests/scheduler/test_background.py -m ''`).
