---
status: green
revised_at: "2026-12-03T23:40:32+00:00"
checked_at: '2026-12-04T01:12:28+00:00'
---

`HealthSidecar.watch_memory_psi` captures `/proc/vmstat`, `/proc/zoneinfo`, `/proc/buddyinfo`, and process metadata before its bounded PSI poll, then attaches evidence when a real stall triggers. Capturing the single-file zone and buddy baselines before slower process scanning ensures an immediate wakeup still brackets the baseline window. Monitoring thresholds and diagnostic admission remain unchanged.

`read_pressure_zones` reads only `/proc/zoneinfo`, requesting at most 262,145 bytes (a 262,144-byte payload plus a truncation sentinel), and retains at most 64 node/zone records. `zone_watermarks.before` and `.after` carry capture-start Unix timestamps, page size in bytes, and available free/min/low/high/boost/managed/present/spanned gauges in pages. `read_pressure_buddyinfo` reads only `/proc/buddyinfo`, requesting at most 65,537 bytes (a 65,536-byte payload plus a truncation sentinel) and retaining at most 64 node/zone records whose `orders` lists give free-block counts at each order (`2^order` pages). Both post-trigger snapshots precede slower process sampling. Missing or malformed gauges stay absent, truncated final lines are discarded, and unavailable reads, incomplete fields, or exhausted budgets set `partial: true`. Watermarks are reported as exposed by the kernel without mechanically adding boost or inferring allocation eligibility from a crossing.

`read_process_io` examines at most 4,096 process entries without reading argv, environment, cwd, process contents, or mapped files. Process identity, start ticks, and major faults survive protected I/O denial while missing counters remain absent. `process_io_evidence` emits at most five readers and five major faulters with explicit rates and interval, discarding missing baselines, PID reuse, resets, and nonpositive intervals. Unified cgroup membership comes from `/proc/<pid>/cgroup`, sampling at most 64 observed groups without recursive traversal and prioritizing libpod/inference, diagnostic, and other CointOS groups. Fixed `memory.pressure`, `memory.events`, and `memory.stat` fields supply PSI totals, limit/OOM events, file refault/restore, and reclaim counters, with inode changes invalidating baselines.

`read_meminfo` also captures `MemFree`, `AnonPages`, `Cached`, and `GPUActive` in KiB so `memory.pressure` and Halogen stall alerts expose host anonymous-memory growth alongside available RAM and swap. `read_halogen_kfd_snapshot` scans at most 4,096 `/proc/<pid>/stat` entries to report top five comm-aggregated RSS consumers (`top_rss_comms`) and reads `/proc/<pid>/status` plus `/sys/class/kfd/kfd/proc/<pid>/stats_*/evicted_ms` for up to four `flash_serve` processes, without reading argv, environment, cwd, or user files. `collect_halogen_stall_evidence` pairs those bounded `meminfo`, `vmstat`, and `kfd_memory` snapshots with `probe_halogen_control_info` (querying Halogen's non-serialized `POST /control {"op":"info"}` endpoint with a two-second timeout for `control_operation`, `epoch`, `owner_count`, and `resident_state_bytes`) and attaches them to `service.unresponsive`, `inference.compaction_storm`, and `inference.engine_wedge` alerts targeting `halogen` before transient competing workloads exit.

Regression checks cover fixed metadata access, zone and buddyinfo byte/record caps, malformed/missing/unavailable inputs, watcher baseline ordering, spurious/no-trigger suppression, protected I/O, cgroup priority, counter resets, identity reuse, invalid paths, comm-RSS aggregation, KFD `evicted_ms` collection, Halogen `/control` info probing, and journal-watcher attachment on compaction-storm and engine-wedge alerts.

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_pressure_zones.py tests/cointos/test_pressure_process_io.py tests/cointos/test_halogen_kfd_evidence.py tests/cointos/test_health_sidecar.py -q
```
