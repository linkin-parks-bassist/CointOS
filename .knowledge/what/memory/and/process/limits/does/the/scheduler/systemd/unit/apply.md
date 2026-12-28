---
status: green
revised_at: "2026-12-28T16:13:04+00:00"
---

`systemd/cointos-scheduler@.service` runs each profile with `Restart=on-failure`, `RestartSec=3` and `KillMode=process`, so a controller restart preserves native worker processes. Commit `02e86396` bounds the scheduler service cgroup with `OOMScoreAdjust=600`, `MemoryHigh=12G`, `MemoryMax=16G` and `MemorySwapMax=2G`; the controller and any unscoped legacy workers remain under that cap.

New workers launch in their own transient systemd user scopes instead of the controller cgroup. `service.worker_launch_command` invokes `systemd-run --user --scope --quiet --collect --slice=cointos-workers.slice` with per-worker `MemoryHigh=10G`, `MemoryMax=12G` and `MemorySwapMax=1G`; it falls back to direct spawn when `systemd-run` or the user bus is unavailable. `systemd/cointos-workers.slice` bounds the aggregate worker scopes at `MemoryHigh=22G`, `MemoryMax=24G`, `MemorySwapMax=2G`. Per-worker limits were raised from 6G/8G on 28 December 2026 after five Android Gradle/Kotlin plus headless-emulator jobs peaked at 6.7-7.6 GiB and livelocked the 6G soft limit (reclaim/refault host PSI up to 45%). On 29 December 2026 a 4-JVM `blastbeat` detector sweep plus concurrent Android Gradle/Kotlin builds peaked near 17 GiB and filled the shared slice's 12G high and 2 GiB swap cap, driving host full PSI to 82% with 4.07M `memory.events high`; commits `b4b66c99` and `eedcaa44` raised the aggregate to 22G/24G and added a regression assertion that at least two full worker allowances fit under the aggregate soft cap. Each scope exits and is collected with its worker; child processes inherit the scope's cgroup and the scheduler process's inherited `oom_score_adj=600`.

Commit `2dfb5ef3` adds `Environment=MALLOC_ARENA_MAX=2`, matching `cointos@.service` and `agent-events@.service`. Without it, the default glibc arena policy let the 32-worker executor create one arena per thread; large JSON payloads left 32 arenas of 32–64 MiB, about 2.1 GiB of anonymous virtual memory and 1.53 GiB RSS at 33 threads. With the cap the same thread count held one large arena and 183–265 MiB RSS.

The installed units live at `~/.config/systemd/user/cointos-scheduler@.service` and `~/.config/systemd/user/cointos-workers.slice` and are installed by `scripts/install`. Syncing the repository files and running `daemon-reload` does not retune an already-active slice by itself: apply the new limits at runtime with `systemctl --user --runtime set-property cointos-workers.slice MemoryHigh=22G MemoryMax=24G` (done on 29 December 2026), and keep the synced file for future activation. A scheduler restart is required for `cointos_scheduler` Python changes to affect newly spawned workers; `MALLOC_ARENA_MAX` is read at first allocation, so it cannot be applied to a running process.

Proof:

```bash
cd /home/david/Projects/CointOS
grep -q '^MemoryMax=16G' systemd/cointos-scheduler@.service
grep -q '^MemoryHigh=22G' systemd/cointos-workers.slice
grep -q '^MemoryMax=24G' systemd/cointos-workers.slice
grep -q "WORKER_SLICE = 'cointos-workers.slice'" cointos_scheduler/service.py
grep -q '^Environment=MALLOC_ARENA_MAX=2' systemd/cointos-scheduler@.service
.venv/bin/python -m unittest tests.scheduler.test_scheduler_unit_resources
```
