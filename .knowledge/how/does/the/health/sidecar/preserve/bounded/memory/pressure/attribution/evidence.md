---
status: green
revised_at: "2026-12-03T09:49:38+00:00"
---

`HealthSidecar.watch_memory_psi` captures `/proc/vmstat`, `/proc/zoneinfo`, `/proc/buddyinfo`, and process metadata before its bounded PSI poll, then attaches evidence when a real stall triggers. Capturing the single-file zone and buddy baselines before slower process scanning ensures an immediate wakeup still brackets the baseline window. Monitoring thresholds and diagnostic admission remain unchanged.

`read_pressure_zones` reads only `/proc/zoneinfo`, requesting at most 262,145 bytes (a 262,144-byte payload plus a truncation sentinel), and retains at most 64 node/zone records. `zone_watermarks.before` and `.after` carry capture-start Unix timestamps, page size in bytes, and available free/min/low/high/boost/managed/present/spanned gauges in pages. `read_pressure_buddyinfo` reads only `/proc/buddyinfo`, requesting at most 65,537 bytes (a 65,536-byte payload plus a truncation sentinel) and retaining at most 64 node/zone records whose `orders` lists give free-block counts at each order (`2^order` pages). Both post-trigger snapshots precede slower process sampling. These remain separate, non-atomic snapshots rather than counter deltas or continuous incident coverage; missing or malformed gauges stay absent, truncated final lines are discarded, and unavailable reads, incomplete fields, or exhausted budgets set `partial: true`. Watermarks are reported as exposed by the kernel without mechanically adding boost or inferring allocation eligibility or causation from a crossing.

`read_process_io` examines at most 4,096 process entries without reading argv, environment, cwd, process contents, or mapped files. Process identity, start ticks, and major faults survive protected I/O denial while missing counters remain absent. `process_io_evidence` emits at most five readers and five major faulters with explicit rates and interval, discarding missing baselines, PID reuse, resets, and nonpositive intervals.

Unified cgroup membership comes from `/proc/<pid>/cgroup`, sampling at most 64 observed groups without recursive traversal and prioritizing libpod/inference, diagnostic, and other CointOS groups. Fixed `memory.pressure`, `memory.events`, and `memory.stat` fields supply PSI totals, limit/OOM events, file refault/restore, and reclaim counters, with inode changes invalidating baselines. Output retains five changing groups ranked by full-stall delta and reports coverage limitations; a faulting kernel worker's membership does not identify the target `mm` or evicting workload.

`process_io.partial` reports skipped processes, unavailable I/O or cgroup evidence, and exhausted budgets with explicit counts. Because this collector improves attribution without repairing an unidentified cause, prefer natural token advancement or a completed turn to verify recovery and avoid repeated direct engine probes that can evict prompt-cache entries.

Regression checks cover fixed metadata access, zone and buddyinfo byte/record caps, malformed/missing/unavailable inputs, watcher baseline ordering, spurious/no-trigger suppression, protected I/O, cgroup priority, counter resets, identity reuse, and invalid paths.

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_pressure_zones.py tests/cointos/test_pressure_process_io.py tests/cointos/test_health_sidecar.py -q
```
