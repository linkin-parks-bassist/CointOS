---
status: green
revised_at: "2026-12-31T18:14:22+00:00"
---

`systemd/cointos-scheduler@.service` runs each profile with `Restart=on-failure`, `RestartSec=3` and `KillMode=process`, so a controller restart preserves native worker processes. Commit `02e86396` bounds the scheduler service cgroup with `OOMScoreAdjust=600`, `MemoryHigh=12G`, `MemoryMax=16G` and `MemorySwapMax=2G`; the controller and any unscoped legacy workers remain under that cap.

New workers launch in their own transient systemd user scopes instead of the controller cgroup. `service.worker_launch_command` invokes `systemd-run --user --scope --quiet --collect --slice=cointos-workers.slice` with per-worker `MemoryHigh=14G`, `MemoryMax=16G` and `MemorySwapMax=1G`; it falls back to direct spawn when `systemd-run` or the user bus is unavailable. `systemd/cointos-workers.slice` bounds the aggregate worker scopes at `MemoryHigh=28G`, `MemoryMax=30G`, `MemorySwapMax=2G`. Commit `e474433b` raised per-worker limits from 10G/12G to 14G/16G and the aggregate from 22G/24G to 28G/30G after a multi-JVM `blastbeat` Gradle/Kotlin test batch in one worker reached 10.4 GiB RAM plus 1 GiB swap and livelocked the 10G high limit with host full PSI near 60% on 29 December 2026. `tests/scheduler/test_scheduler_unit_resources.py` requires at least two full worker allowances under the aggregate soft cap and the measured build working set. Children inherit the worker cgroup and `oom_score_adj=600`. Systemd collects a scope only after its last process exits. `worker.launch` uses `processes.worker_child` to arm Linux `PR_SET_PDEATHSIG` before exec, checking the parent PID after arming so early worker death cannot strand the native server. This protects the direct child even during controller downtime, not arbitrary grandchildren. Normal unwinding stops the server in `worker.work`; deliberate scheduler teardown signals the process group. `service.reconcile_death` owns recovery. The slow `tests/scheduler/test_pidfd_lifecycle.py` checks server death and original scope collection after worker-only SIGKILL.

Commit `2dfb5ef3` adds `Environment=MALLOC_ARENA_MAX=2`, matching `cointos@.service` and `agent-events@.service`. Without it, the default glibc arena policy let the 32-worker executor create one arena per thread; large JSON payloads left 32 arenas of 32–64 MiB, about 2.1 GiB of anonymous virtual memory and 1.53 GiB RSS at 33 threads. With the cap the same thread count held one large arena and 183–265 MiB RSS.

The installed units live at `~/.config/systemd/user/cointos-scheduler@.service` and `~/.config/systemd/user/cointos-workers.slice` and are installed by `scripts/install`. Syncing the repository files and running `daemon-reload` does not retune an already-active slice by itself: apply the new limits at runtime with `systemctl --user set-property cointos-workers.slice MemoryHigh=28G MemoryMax=30G`, and keep the synced file for future activation. A scheduler restart is required for `cointos_scheduler` Python changes to affect newly spawned workers (done 10:00:57 on 29 December 2026); `MALLOC_ARENA_MAX` is read at first allocation, so it cannot be applied to a running process.

Proof:

```bash
cd /home/david/Projects/CointOS
grep -q '^MemoryMax=16G' systemd/cointos-scheduler@.service
grep -q '^MemoryHigh=28G' systemd/cointos-workers.slice
grep -q '^MemoryMax=30G' systemd/cointos-workers.slice
grep -q "WORKER_SLICE = 'cointos-workers.slice'" cointos_scheduler/service.py
grep -q '^Environment=MALLOC_ARENA_MAX=2' systemd/cointos-scheduler@.service
.venv/bin/python -m pytest tests/scheduler/test_scheduler_unit_resources.py -q
```
