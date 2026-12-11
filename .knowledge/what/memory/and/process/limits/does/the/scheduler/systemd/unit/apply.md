---
status: green
revised_at: "2026-12-11T05:43:43+00:00"
---

`systemd/cointos-scheduler@.service` runs each profile with `Restart=on-failure`, `RestartSec=3` and `KillMode=process`, so a controller restart preserves native worker processes. It sets no `MemoryMax` or `MemoryHigh`; the service cgroup runs with `memory.max=max` and is not a kernel memory boundary.

Commit `2dfb5ef3` adds `Environment=MALLOC_ARENA_MAX=2`, matching `cointos@.service` and `agent-events@.service`. Without it, the default glibc arena policy let the 32-worker executor create one arena per thread; large JSON payloads left 32 arenas of 32–64 MiB, about 2.1 GiB of anonymous virtual memory and 1.53 GiB RSS at 33 threads. With the cap the same thread count held one large arena and 183–265 MiB RSS.

The installed unit lives at `~/.config/systemd/user/cointos-scheduler@.service` and is installed from this file; changing the repository copy alone does not affect a running service until the unit is synced, `daemon-reload` runs, and the service restarts. `MALLOC_ARENA_MAX` is read at first allocation, so it cannot be applied to a running process.

Proof:

```bash
cd /home/david/Projects/CointOS
grep -q '^Environment=MALLOC_ARENA_MAX=2' systemd/cointos-scheduler@.service
grep -q '^Environment=MALLOC_ARENA_MAX=2' "$HOME/.config/systemd/user/cointos-scheduler@.service"
```
