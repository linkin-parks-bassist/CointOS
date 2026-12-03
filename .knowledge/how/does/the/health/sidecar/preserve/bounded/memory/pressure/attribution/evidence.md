---
status: green
revised_at: "2026-12-03T08:10:00+00:00"
---

`HealthSidecar.watch_memory_psi` captures `/proc/vmstat` and process metadata immediately before its bounded PSI poll, then attaches counter deltas on a real stall trigger. Monitoring thresholds and diagnostic admission are unchanged.

`read_process_io` examines at most 4,096 process entries. It reads stat identity/starttime and major faults independently of protected I/O counters, so `/proc/<pid>/io` denial no longer discards kernel-worker or other-UID fault evidence. It never reads argv, environment, cwd, process contents or mapped files. Missing counters remain absent rather than zero. `process_io_evidence` emits at most five readers and five major faulters with explicit rates and sampling interval; missing baselines, PID reuse, resets and nonpositive intervals produce no invented increments.

Unified cgroup membership comes from `/proc/<pid>/cgroup`. At most 64 distinct observed groups are sampled, prioritizing libpod/inference, diagnostic and other CointOS groups before unrelated groups. No recursive cgroup traversal is performed. Fixed fields from `memory.pressure`, `memory.events` and `memory.stat` provide PSI totals, memory-limit/OOM events, file refault/restore and reclaim counters. Cgroup inode changes invalidate the baseline. Output retains at most five changing groups ranked by full-stall delta and reports coverage limitations. Cgroup membership of a faulting kernel worker does not identify the target address space or evicting workload; PSI alone does not establish causation.

`process_io.partial` reports skipped processes, unavailable I/O/cgroup evidence or exhausted budgets. Explicit I/O-unavailable and cgroup coverage counts accompany it. The collector is diagnostic evidence, not a repair for an unidentified memory-pressure cause. An idle scheduler or recovered PSI cannot establish stalled-agent recovery; verify real token advancement or a completed turn, using a bounded direct engine probe only to verify otherwise-idle engine generation.

Regression checks cover protected I/O with readable stat, bounded metadata-only access, cgroup budget priority, missing and reset counters, process exit/PID reuse, cgroup inode reuse, invalid cgroup paths and watcher attachment.

Proof:

```bash
.venv/bin/python -m pytest tests/cointos/test_pressure_process_io.py tests/cointos/test_health_sidecar.py -q
```
