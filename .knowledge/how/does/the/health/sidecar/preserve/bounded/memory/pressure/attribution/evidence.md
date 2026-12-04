---
status: green
revised_at: "2026-12-04T03:08:37+00:00"
checked_at: "2026-12-04T01:12:28+00:00"
---

`HealthSidecar.watch_memory_psi` captures `/proc/vmstat`, `/proc/zoneinfo`, `/proc/buddyinfo`, and process metadata before its bounded PSI poll, then attaches evidence when a real stall triggers. Taking the single-file zone and buddy baselines before slower process scanning ensures an immediate wakeup still brackets the baseline window. When a `POLLPRI` wakeup arrives within the 2 s PSI window, the watcher falls back to the preceding poll's baseline (up to three windows old) so a stall straddling the poll timeout cannot collapse `vmstat_delta`, zone/buddy baselines, and `process_io` into a short post-stall tail; refreshing `last_total` on idle timeouts keeps `stall_delta_ms` and spurious-wakeup filtering scoped to the bracketed window rather than prior sub-threshold drift. Monitoring thresholds and diagnostic admission remain unchanged.

`read_pressure_zones` reads only `/proc/zoneinfo`, requesting at most 262,145 bytes (262,144-byte payload plus truncation sentinel) and retaining at most 64 node/zone records. `zone_watermarks.before` and `.after` carry capture-start Unix timestamps, page size in bytes, and available free/min/low/high/boost/managed/present/spanned gauges in pages. `read_pressure_buddyinfo` reads only `/proc/buddyinfo`, requesting at most 65,537 bytes (65,536-byte payload plus sentinel) and retaining at most 64 node/zone records whose `orders` lists give free-block counts at each `2^order` pages. Both post-trigger snapshots precede slower process sampling. Missing or malformed gauges stay absent, truncated final lines are discarded, and unavailable reads, incomplete fields, or exhausted budgets set `partial: true`. Watermarks are reported as exposed without mechanically adding boost or inferring allocation eligibility.

`read_process_io` examines at most 4,096 process entries without reading argv, environment, cwd, process contents, or mapped files, capturing `read_bytes` and `write_bytes` from `/proc/<pid>/io`. Process identity, start ticks, and major faults survive protected I/O denial while missing counters remain absent. `process_io_evidence` emits at most five readers (`top_readers`), five writers (`top_writers`), and five major faulters (`top_major_faulters`) with explicit rates and interval, discarding missing baselines, PID reuse, resets, and nonpositive intervals. Unified cgroup membership comes from `/proc/<pid>/cgroup`, sampling at most 64 observed groups without recursive traversal and prioritizing libpod/inference, diagnostic, and other CointOS groups. Fixed `memory.pressure`, `memory.events`, and `memory.stat` fields supply PSI totals, limit/OOM events, file refault/restore, and reclaim counters, with inode changes invalidating baselines.

`read_meminfo` also captures `MemFree`, `AnonPages`, `Cached`, and `GPUActive` in KiB. `read_halogen_kfd_snapshot` scans at most 4,096 `/proc/<pid>/stat` entries for top five comm-aggregated RSS consumers (`top_rss_comms`) and reads `/proc/<pid>/status` plus `/sys/class/kfd/kfd/proc/<pid>/stats_*/evicted_ms` for up to four `flash_serve` processes without reading argv, environment, cwd, or user files. `collect_halogen_stall_evidence` pairs those bounded snapshots with `probe_halogen_control_info` (`POST /control {"op":"info"}`, 2 s timeout) and attaches them to `service.unresponsive`, `inference.compaction_storm`, and `inference.engine_wedge` alerts targeting `halogen`.

Regression checks cover fixed metadata access, byte/record caps, malformed/unavailable inputs, watcher baseline ordering, previous-poll baseline retention across the 2 s timeout, spurious-wakeup suppression after idle drift, protected I/O, `top_writers` ranking and negative-counter rejection, cgroup priority, counter resets, identity reuse, invalid paths, comm-RSS aggregation, KFD `evicted_ms`, Halogen `/control` probing, and journal-watcher attachment.

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_pressure_zones.py tests/cointos/test_pressure_process_io.py tests/cointos/test_halogen_kfd_evidence.py tests/cointos/test_health_sidecar.py -q
```
