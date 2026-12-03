---
status: green
revised_at: "2026-12-03T08:35:59+00:00"
---

`HealthSidecar.watch_memory_psi` captures `/proc/vmstat`, process metadata and zone gauges before its bounded PSI poll, then attaches evidence on a real stall trigger. Monitoring thresholds and diagnostic admission are unchanged.

`read_pressure_zones` reads only `/proc/zoneinfo`, requesting at most 262145 bytes (262144-byte payload plus one truncation sentinel), and retains at most 64 node/zone records. `zone_watermarks.before` and `.after` carry capture-start Unix timestamps, page size in bytes and available free/min/low/high/boost/managed/present/spanned gauges in pages. The after snapshot precedes slower process sampling. These are separate, non-atomic snapshots, not counter deltas or continuous incident coverage. Missing/malformed gauges remain absent; unavailable reads, incomplete required fields and exhausted budgets explicitly mark partial evidence. A truncated final line is discarded. No paths, contents, mappings, tuning or extra inference requests are involved. Watermarks are reported as the kernel exposes them; do not mechanically add boost or infer allocation eligibility or causation from a crossing.

`read_process_io` examines at most 4096 process entries. Stat identity/starttime and major faults survive protected I/O denial. It never reads argv, environment, cwd, process contents or mapped files. Missing counters remain absent. `process_io_evidence` emits at most five readers and five major faulters with explicit rates and interval; missing baselines, PID reuse, resets and nonpositive intervals produce no invented increments.

Unified membership comes from `/proc/<pid>/cgroup`. At most 64 observed groups are sampled, prioritizing libpod/inference, diagnostic and other CointOS groups. No recursive cgroup traversal occurs. Fixed `memory.pressure`, `memory.events` and `memory.stat` fields provide PSI totals, limit/OOM events, file refault/restore and reclaim counters. Inode changes invalidate baselines. Output retains five changing groups ranked by full-stall delta and reports coverage limitations. A faulting kernel worker's membership does not identify the target mm or evicting workload.

`process_io.partial` reports skipped processes, unavailable I/O/cgroup evidence or exhausted budgets, with explicit coverage counts. This collector improves attribution rather than repairing an unidentified cause. Recovered PSI or idle scheduler counters do not establish agent recovery; prefer natural token advancement or a completed turn. Avoid repeated direct engine probes because they can evict prompt-cache entries.

Regression checks cover fixed metadata access, zone byte/record caps, malformed/missing/unavailable gauges, watcher attachment and spurious/no-trigger suppression, protected I/O, cgroup priority, counter resets, identity reuse and invalid paths.

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_pressure_zones.py tests/cointos/test_pressure_process_io.py tests/cointos/test_health_sidecar.py -q
```
