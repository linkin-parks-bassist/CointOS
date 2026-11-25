---
status: green
revised_at: "2026-11-26T08:48:04+11:00"
---

CointOS no longer owns the shared model. It is intentionally stopped and disabled while the independent agent-runtime/agent-inference services own Halogen/QFN. Do not start CointOS or use up/go for normal recovery. The sibling runtime tree's how/does/the/runtime/own/native/local/inference.md owns current engine supervision and cache recovery.

For an explicitly authorized legacy CointOS rollback only, inspect daemon/Lemonade health and the memory guard before diagnosing a crash. A healthy daemon with no model, guard rung3/killed=true and an explicit unload indicates deliberate shedding; inspect memory.events before claiming kernel OOM. Recovery requires the configured calm interval and both host reserve and server-cgroup headroom. Host MemAvailable alone can miss orphan tmpfs KV charged to inference.slice after the producing process disappears.

Inventory configured and retired cache namespaces by metadata against live ledger/reservation references. Remove only verified untracked, unused disposable files; never read private KV, move it to disk, clear active snapshots or weaken controls to force a load. Historical evidence: four unused /dev/shm/cointos-mtp-q8-3 files occupied9,818,193,920 allocated bytes; reclaiming them allowed the legacy guard to reload. This explains the accounting hazard, not current engine ownership.

Any explicitly requested rollback must first hand GPU ownership back cleanly, preserve session/history boundaries and independently verify model loading, inference, slot configuration and headroom. A reload alone does not prove long-prompt/checkpoint stability.
